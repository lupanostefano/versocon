"""What the new workspace asks the engine: thumbnails, live compression, A4 pages, trimming, comparison PDF."""
import io

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import main
from app.main import OUT_DIR, app
from converters import comparison, documents, pdfedit, video

client = TestClient(app)


def _image(fmt="PNG", size=(1200, 800)) -> bytes:
    out = io.BytesIO()
    Image.effect_noise(size, 60).convert("RGB").save(out, fmt)
    return out.getvalue()


def _pdf(*pages: str) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_text((72, 72), text)
    return doc.tobytes()


@pytest.mark.parametrize("fmt,ext", [("TIFF", "tif"), ("PNG", "png")])
def test_thumb_is_a_small_jpeg_and_leaves_no_file(fmt, ext):
    before = set(OUT_DIR.glob("*"))
    r = client.post("/api/thumb", files={"file": (f"a.{ext}", _image(fmt))}, data={"side": 300})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert max(Image.open(io.BytesIO(r.content)).size) == 300
    assert set(OUT_DIR.glob("*")) == before


def test_thumb_refuses_what_it_cannot_read():
    assert client.post("/api/thumb", files={"file": ("a.png", b"no")}).status_code == 400
    assert client.post("/api/thumb", files={"file": ("a.exe", b"no")}).status_code == 400


def test_compression_preview_matches_the_saved_file_and_saves_nothing():
    data, before = _image("PNG"), set(OUT_DIR.glob("*"))
    send = {"files": {"file": ("a.png", data)}, "data": {"fmt": "jpeg", "quality": 60}}
    seen = client.post("/api/compress-image", files=send["files"], data={**send["data"], "preview": "true"})
    assert seen.status_code == 200 and seen.headers["content-type"] == "image/jpeg"
    assert set(OUT_DIR.glob("*")) == before
    saved = client.post("/api/compress-image", **send).json()["results"][0]
    assert saved["size"] == len(seen.content)


def test_images_to_a4_pages_with_margin():
    out = documents.images_to_pdf([("a.png", _image()), ("b.png", _image(size=(600, 900)))], page="a4", margin=28)
    with pymupdf.open(stream=out) as doc:
        wide, tall = doc
        assert (round(wide.rect.width), round(wide.rect.height)) == (842, 595)
        assert (round(tall.rect.width), round(tall.rect.height)) == (595, 842)
        for page in doc:
            box = page.get_image_info()[0]["bbox"]
            assert box[0] >= 27.9 and box[1] >= 27.9 and box[2] <= page.rect.width - 27.9


def test_images_pages_keep_their_size_without_options():
    plain = documents.images_to_pdf([("a.png", _image())])
    with pymupdf.open(stream=plain) as doc:
        assert tuple(round(v) for v in doc[0].get_image_info()[0]["bbox"]) == tuple(round(v) for v in doc[0].rect)


def test_interval_arguments():
    assert video._interval(None, None, 12.0) == ([], [], 12.0)
    assert video._interval(2, 5, 12.0) == (["-ss", "2.0"], ["-t", "3.0"], 3.0)
    assert video._interval(2, None, None) == (["-ss", "2.0"], [], None)
    for bad in ((-1, None), (5, 5), (20, None), (float("nan"), None), (0, float("inf"))):
        with pytest.raises(ValueError):
            video._interval(*bad, 12.0)


@pytest.mark.skipif(not video.ffmpeg_available(), reason="ffmpeg missing")
@pytest.mark.parametrize("make,name", [(video.transcode, "o.mp4"), (video.extract_audio, "o.mp3"), (video.extract_audio, "o.m4a")])
def test_every_output_can_be_trimmed(tmp_path, make, name):
    ff = video._find_ffmpeg_or_raise()
    src, dst = tmp_path / "s.mp4", tmp_path / name
    video._run_ffmpeg(ff, ["-f", "lavfi", "-i", "testsrc=d=6:s=160x120:r=10", "-f", "lavfi", "-i", "sine=d=6",
                           "-c:v", "libx264", "-c:a", "aac", "-shortest"], src)
    make(str(src), str(dst), fmt=dst.suffix[1:], start=1, end=3)
    assert video._duration(video._probe(ff, str(dst))) == pytest.approx(2, abs=0.25)


def test_changed_words_are_marked():
    left, right = comparison.marked("consegna in sei settimane", "consegna in otto settimane")
    assert left == "consegna in <del>sei</del> settimane" and right == "consegna in <ins>otto</ins> settimane"
    assert comparison.marked("<b>", "<b>") == ("&lt;b&gt;", "&lt;b&gt;")


def test_comparison_report_is_a_readable_pdf():
    r = client.post("/api/pdf-compare-report", headers={"X-VersoCon-Lang": "it"}, files={
        "original": ("prima.pdf", _pdf("Consegna in sei settimane")), "revised": ("dopo.pdf", _pdf("Consegna in otto settimane")),
    })
    assert r.status_code == 200
    with pymupdf.open(stream=client.get(r.json()["results"][0]["download"]).content) as doc:
        text = "".join(page.get_text() for page in doc)
    for word in ("prima.pdf", "dopo.pdf", "sei", "otto", "Pagina 1"):
        assert word in text


def test_light_theme_is_a_valid_preference():
    from app.preferences import Preferences
    assert Preferences(theme="light").theme == "light"


# ── what the new desk asks of the engine ────────────────────────────────────
def _lines(spacing: float = 12) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        for row in range(6):
            page.insert_text((60, 140 + row * spacing), f"riga {row} IBAN IT60X{row} Mario Rossi", fontsize=11)
        return doc.tobytes()


def _share(rect, page) -> list[float]:
    return [rect.x0 / page.width * 100, rect.y0 / page.height * 100,
            rect.width / page.width * 100, rect.height / page.height * 100]


def test_a_drawn_box_removes_its_line_and_not_the_next_ones():
    data = _lines()
    with pymupdf.open(stream=data) as doc:
        box = _share(doc[0].search_for("riga 3 IBAN")[0], doc[0].rect)
    with pymupdf.open(stream=pdfedit.redact(data, rects=[box], page=1)) as doc:
        text = doc[0].get_text()
    assert "riga 3" not in text and "Mario Rossi" in text
    for row in (0, 1, 2, 4, 5):
        assert f"riga {row} IBAN IT60X{row} Mario Rossi" in text


def test_a_large_box_leaves_no_text_behind():
    data = _lines()
    with pymupdf.open(stream=pdfedit.redact(data, rects=[[0, 10, 100, 30]], page=1)) as doc:
        assert doc[0].get_text().strip() == ""


def test_selected_words_are_marked_where_they_are():
    data = _lines()
    with pymupdf.open(stream=data) as doc:
        word = doc[0].search_for("riga 2 IBAN")[0]
        box = _share(word, doc[0].rect)
    out = pdfedit.annotate_text(data, 1, "", "highlight", boxes=[box])
    with pymupdf.open(stream=out) as doc:
        page = doc[0]
        marks = list(page.annots())
        assert len(marks) == 1 and marks[0].type[1] == "Highlight"
        assert abs(marks[0].rect.y0 - word.y0) < 4 and abs(marks[0].rect.x1 - word.x1) < 6


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_stamp_text_sits_in_the_middle_of_its_frame(rotate):
    out = pdfedit.add_stamp(_lines(), 1, "PAGATO", 30, 45, 30, 20, rotate=rotate)
    with pymupdf.open(stream=out) as doc:
        where, page = doc[0].search_for("PAGATO")[0], doc[0].rect
        assert abs((where.x0 + where.x1) / 2 / page.width * 100 - 45) < 1.5
        assert abs((where.y0 + where.y1) / 2 / page.height * 100 - 55) < 1.5


def test_showing_a_result_in_the_app_does_not_count_as_saving_it():
    result = client.post("/api/pdf-edit", files={"file": ("a.pdf", _pdf("one", "two"))},
                         data={"action": "rotate", "angle": "90"}).json()["results"][0]
    name = result["download"].rsplit("/", 1)[1]
    client.get(result["download"], headers={"X-VersoCon-Preview": "1"})
    assert name in main._UNSAVED
    client.get(result["download"])
    assert name not in main._UNSAVED
