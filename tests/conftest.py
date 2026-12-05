"""Config pytest condivisa.

Il TestClient di Starlette invia `Host: testserver`: lo ammettiamo SOLO nei
test, prima che `app.main` venga importato dai moduli di test.
"""
import os
import zipfile

import pytest

os.environ.setdefault("VERSOCON_EXTRA_HOSTS", "testserver")

_ENGINE_ENV_VARS = ("TESSERACT_CMD", "TESSDATA_PREFIX", "VERSOCON_OFFICE_CMD", "VERSOCON_DWG2DXF")


@pytest.fixture
def office_docx(tmp_path):
    """Two distinct pages in a minimal, readable DOCX."""
    path = tmp_path / "Rapporto – 日本語.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
        </Types>""")
        package.writestr("_rels/.rels", """<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
          <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
        </Relationships>""")
        package.writestr("word/document.xml", """<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
          <w:body><w:p><w:r><w:t>Office first page</w:t></w:r></w:p>
          <w:p><w:r><w:br w:type="page"/><w:t>Office second page</w:t></w:r></w:p>
          <w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body>
        </w:document>""")
    return path


@pytest.fixture(autouse=True)
def _isolate_engine_env():
    """Isola il rilevamento dei motori nei test che cambiano ambiente e percorsi."""
    from converters import extract as _extract

    saved = {k: os.environ.get(k) for k in _ENGINE_ENV_VARS}
    _extract.reset_ocr_cache()
    yield
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    _extract.reset_ocr_cache()

@pytest.fixture
def cad_font_files(tmp_path):
    """Minimal test-owned outline and stroke fonts covering A, x, p and space."""
    import struct
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    ttf = tmp_path / "Fixture.ttf"
    shx = tmp_path / "Stroke.shx"
    glyphs = [".notdef", "space", "A", "x", "p"]
    font = FontBuilder(1000, isTTF=True)
    font.setupGlyphOrder(glyphs)
    font.setupCharacterMap({32: "space", 65: "A", 120: "x", 112: "p"})
    outlines = {}
    for name in glyphs:
        pen = TTGlyphPen(None)
        if name != "space":
            pen.moveTo((20, 0))
            pen.lineTo((300, 700 if name == "A" else 450))
            pen.lineTo((580, 0))
            pen.closePath()
        outlines[name] = pen.glyph()
    font.setupGlyf(outlines)
    font.setupHorizontalMetrics({name: (650, 0) for name in glyphs})
    font.setupHorizontalHeader(ascent=800, descent=-200)
    font.setupNameTable({"familyName": "VersoCon QA", "styleName": "Regular"})
    font.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    font.setupPost()
    font.save(ttf)
    stroke = bytes([8, 3, 7, 8, 3, 249, 2, 8, 2, 0, 0])
    records = {0: b"VersoCon QA\0\x0a\x02\0\0", 32: b"\0\x02\x08\x04\0\0",
               65: b"\0" + stroke, 112: b"\0" + stroke, 120: b"\0" + stroke}
    shx.write_bytes(b"AutoCAD-86 shapes 1.0\r\n\x1a" + struct.pack("<HHH", min(records), max(records), len(records))
                    + b"".join(struct.pack("<HH", code, len(data)) for code, data in records.items())
                    + b"".join(records.values()) + b"EOF")
    return ttf, shx
