"""Config pytest condivisa.

Il TestClient di Starlette invia `Host: testserver`: lo ammettiamo SOLO nei
test, prima che `app.main` venga importato dai moduli di test.
"""
import os
import zipfile

import pytest

os.environ.setdefault("VERSOCON_EXTRA_HOSTS", "testserver")

_ENGINE_ENV_VARS = ("TESSERACT_CMD", "TESSDATA_PREFIX")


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
