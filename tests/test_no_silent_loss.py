"""Nothing the user gives to VersoCon may disappear without a word."""
from __future__ import annotations

import io
import zipfile

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageCms

from app.main import app
from converters import documents, images, tools
from converters.errors import UserError

client = TestClient(app, base_url="http://127.0.0.1")


def _pdf(pages: int, label: str = "Pagina", *, toc=None, title: str = "", password: str = "") -> bytes:
    with pymupdf.open() as doc:
        for number in range(1, pages + 1):
            doc.new_page(width=200, height=200).insert_text((20, 40), f"{label} {number}")
        if toc:
            doc.set_toc(toc)
        if title:
            doc.set_metadata({"title": title})
        if password:
            return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)
        return doc.tobytes()


def _image(fmt: str = "PNG", size=(40, 20), mode: str = "RGB", color=(200, 30, 30), **save) -> bytes:
    Image.new(mode, size, color).save(buffer := io.BytesIO(), fmt, **save)
    return buffer.getvalue()


def _open(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img.load()
    return img


def _texts(data: bytes) -> list[str]:
    with pymupdf.open(stream=data) as doc:
        return [page.get_text().strip() for page in doc]


# ── pages ──────────────────────────────────────────────────────────────────
def test_every_page_of_a_long_pdf_becomes_an_image():
    answer = client.post("/api/convert-pdf-to-images", data={"dpi": 72},
                         files={"file": ("lungo.pdf", _pdf(105), "application/pdf")}).json()
    names = [entry["name"] for entry in answer["results"]]
    assert answer["pages"] == len(names) == 105
    assert names == sorted(names)
    assert all(client.get(entry["download"]).status_code == 200 for entry in answer["results"][::26])


def test_too_many_pages_is_an_error_and_not_a_cut(monkeypatch):
    monkeypatch.setattr(documents, "MAX_DOC_PAGES", 3)
    answer = client.post("/api/convert-pdf-to-images", files={"file": ("a.pdf", _pdf(4), "application/pdf")},
                         headers={"X-Lang": "en"})
    assert answer.status_code == 400
    assert "4" in answer.json()["detail"] and "3" in answer.json()["detail"]


@pytest.mark.parametrize("pages,expected", [("1-3, 7", [1, 2, 3, 7]), ("4-", [4, 5, 6, 7, 8]), ("8, 1", [8, 1])])
def test_split_accepts_pages_as_people_write_them(pages, expected):
    parts, count, total = tools.split_pages(_pdf(8), pages)
    assert (count, total) == (len(expected), 8)
    assert _texts(parts[0][1]) == [f"Pagina {n}" for n in expected]


def test_split_one_file_per_page_and_missing_pages():
    answer = client.post("/api/split-pdf", data={"pages": "2-4", "separate": "true"},
                         files={"file": ("doc.pdf", _pdf(5), "application/pdf")}).json()
    assert [entry["name"].startswith(f"doc_pag{n}") for n, entry in enumerate(answer["results"], 2)] == [True] * 3
    refused = client.post("/api/split-pdf", data={"pages": "3-9"},
                          files={"file": ("doc.pdf", _pdf(5), "application/pdf")})
    assert refused.status_code == 400 and "9" in refused.json()["detail"]


def test_merge_keeps_bookmarks_and_title():
    merged = tools.merge_pdfs([
        ("Contratto.pdf", _pdf(3, "A", toc=[[1, "Premessa", 1], [2, "Costi", 3]], title="Contratto 2026")),
        ("Allegato.pdf", _pdf(2, "B", toc=[[1, "Foto", 2]])),
    ])
    with pymupdf.open(stream=merged) as doc:
        assert doc.metadata["title"] == "Contratto 2026"
        assert doc.get_toc() == [[1, "Contratto", 1], [2, "Premessa", 1], [3, "Costi", 3],
                                 [1, "Allegato", 4], [2, "Foto", 5]]


def test_merge_names_the_locked_file():
    with pytest.raises(UserError) as error:
        tools.merge_pdfs([("a.pdf", _pdf(1)), ("segreto.pdf", _pdf(1, password="x"))])
    assert "segreto.pdf" in str(error.value)
    answer = client.post("/api/merge-pdfs", files=[
        ("files", ("a.pdf", _pdf(1), "application/pdf")),
        ("files", ("segreto.pdf", _pdf(1, password="x"), "application/pdf"))])
    assert answer.status_code == 400 and answer.json()["detail"].startswith("segreto.pdf: PDF protetto")


# ── files ──────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", ["a,b.png", "50% #1.png", "perché + più.png", "日本.png"])
def test_links_and_zip_survive_any_name(name):
    first = client.post("/api/convert", data={"fmt": "webp"}, files={"files": (name, _image(), "image/png")}).json()
    second = client.post("/api/convert", data={"fmt": "webp"},
                         files={"files": (name, _image(color=(0, 0, 250)), "image/png")}).json()
    one, two = first["results"][0], second["results"][0]
    assert one["name"] != two["name"], "the second result must not replace the first"
    assert client.get(one["download"]).content != client.get(two["download"]).content
    for answer in (client.post("/api/download", data={"names": [one["name"], two["name"]]}),
                   client.get("/api/download", params={"names": [one["name"], two["name"]]})):
        assert set(zipfile.ZipFile(io.BytesIO(answer.content)).namelist()) == {one["name"], two["name"]}


def test_renaming_never_gives_the_same_name_twice():
    names = tools.rename_preview(["IMG_a.jpg", "a.jpg", "A.JPG"], mode="find", value="IMG_")
    assert len({name.casefold() for name in names}) == 3
    assert tools.rename_preview(["foto_bozza_1.jpg"], mode="find", value="bozza", replace="ok") == ["foto_ok_1.jpg"]
    assert tools.rename_preview(["a.jpg"], mode="number", value="gita", sep="_") == ["gita_1.jpg"]


# ── pictures ───────────────────────────────────────────────────────────────
def _exif(orientation: int) -> Image.Exif:
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = "Marca"
    return exif


def test_phone_photo_with_a_second_frame_stays_upright_and_keeps_exif():
    Image.new("RGB", (40, 20), (9, 90, 9)).save(
        raw := io.BytesIO(), "MPO", save_all=True, append_images=[Image.new("RGB", (10, 5))], exif=_exif(6))
    result = _open(images.convert_bytes(raw.getvalue(), "jpeg"))
    assert result.size == (20, 40)
    assert result.getexif()[0x010F] == "Marca" and result.getexif()[0x0112] == 1
    assert not _open(images.convert_bytes(raw.getvalue(), "jpeg", strip_exif=True)).getexif()


@pytest.mark.parametrize("fmt", ["jpeg", "png", "webp"])
def test_colour_profile_is_kept(fmt):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    assert _open(images.convert_bytes(_image(icc_profile=profile), fmt)).info.get("icc_profile") == profile


@pytest.mark.parametrize("fmt,transparent", [("png", True), ("webp", True), ("gif", True), ("jpeg", False)])
def test_transparency_survives_where_the_format_allows_it(fmt, transparent):
    result = _open(images.convert_bytes(_image(mode="RGBA", color=(255, 0, 0, 0)), fmt))
    pixel = result.convert("RGBA").getpixel((5, 5))
    assert pixel[3] == 0 if transparent else pixel == (255, 255, 255, 255)


def test_sixteen_bit_scan_is_not_burnt_to_white():
    Image.new("I;16", (30, 30), 0x8000).save(raw := io.BytesIO(), "PNG")
    assert abs(_open(images.convert_bytes(raw.getvalue(), "jpeg")).convert("L").getpixel((5, 5)) - 128) < 4


def _tiff(pages: int) -> bytes:
    frames = [Image.new("RGB", (60, 80), (40 * n, 0, 0)) for n in range(pages)]
    frames[0].save(raw := io.BytesIO(), "TIFF", save_all=True, append_images=frames[1:])
    return raw.getvalue()


def test_every_page_of_a_tiff_is_converted():
    answer = client.post("/api/convert", data={"fmt": "png"}, files={"files": ("fax.tif", _tiff(3), "image/tiff")})
    assert len(answer.json()["results"]) == 3
    assert len(_texts(documents.images_to_pdf([("fax.tif", _tiff(3))]))) == 3


def test_animation_stays_animated():
    frames = [Image.new("RGB", (20, 20), color) for color in ("red", "green", "blue")]
    frames[0].save(raw := io.BytesIO(), "GIF", save_all=True, append_images=frames[1:], duration=[50, 100, 150])
    for fmt in ("gif", "webp"):
        result = _open(images.convert_bytes(raw.getvalue(), fmt))
        assert result.n_frames == 3


def test_damaged_picture_gives_a_readable_error():
    answer = client.post("/api/convert", files={"files": ("x.jpg", b"not an image", "image/jpeg")})
    message = answer.json()["detail"]["results"][0]["error"]
    assert answer.status_code == 422 and "BytesIO" not in message and "leggibile" in message


# ── pictures to PDF ────────────────────────────────────────────────────────
def test_photo_pdf_is_upright_printable_and_lossless():
    raw = _image("JPEG", size=(4000, 3000), exif=_exif(1))
    turned = _image("JPEG", size=(4000, 3000), exif=_exif(6))
    with pymupdf.open(stream=documents.images_to_pdf([("a.jpg", raw), ("b.jpg", turned)])) as doc:
        wide, tall = doc[0].rect, doc[1].rect
        assert wide.width > wide.height and tall.height > tall.width
        assert max(*wide.br, *tall.br) <= 842.5, "a photo page must fit an A4 sheet"
        assert doc.extract_image(doc[0].get_images()[0][0])["image"] == raw, "untouched JPEG expected"


def test_scan_keeps_its_real_size():
    with pymupdf.open(stream=documents.images_to_pdf([("a5.png", _image(size=(1748, 2480), dpi=(300, 300)))])) as doc:
        assert abs(doc[0].rect.width - 419.5) < 2 and abs(doc[0].rect.height - 595) < 2


def test_heic_and_gif_can_become_a_pdf():
    if not images.HEIF_AVAILABLE:
        pytest.skip("pillow-heif non disponibile")
    heic = _image("HEIF", size=(64, 48))
    answer = client.post("/api/convert-images-to-pdf", files=[
        ("files", ("foto.heic", heic, "image/heic")), ("files", ("x.gif", _image("GIF"), "image/gif"))])
    assert answer.status_code == 200, answer.text
    assert answer.json()["images"] == 2
