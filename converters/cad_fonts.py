"""Use only fonts explicitly provided for a conversion."""
from __future__ import annotations

import math
import unicodedata

from ezdxf.addons.drawing import RenderContext
from ezdxf.addons.drawing.unified_text_renderer import UnifiedTextRenderer
from ezdxf.entities.mtext import ColumnType
from ezdxf.fonts import fonts, shapefile
from ezdxf.path import Path
from ezdxf.tools.text import has_inline_formatting_codes, plain_text

from converters.cad import MAX_FONTS, MAX_FONT_BYTES, CadError, font_key


class _ExplicitShapeFont(fonts.ShapeFileFont):
    def __init__(self, path):
        self.shapes = shapefile.readfile(str(path))
        super().__init__(path.name, 1)

    def create_cache(self, _):
        return shapefile.GlyphCache(self.shapes)


class ExplicitFonts(UnifiedTextRenderer):
    def __init__(self, directory=None):
        super().__init__()
        self.loaded = {}
        self.verified = set()
        if directory is None or not directory.is_dir():
            return
        files = list(directory.iterdir())
        if len(files) > MAX_FONTS:
            raise CadError("cad.font_limit")
        for path in files:
            key = font_key(path.name)
            if not key or key in self.loaded or not path.is_file() or path.is_symlink():
                raise CadError("cad.font_invalid")
            if path.stat().st_size > MAX_FONT_BYTES:
                raise CadError("cad.font_limit")
            try:
                if key.endswith(".shx"):
                    font = _ExplicitShapeFont(path)
                else:
                    with path.open("rb") as stream:
                        if stream.read(4) != b"\x00\x01\x00\x00":
                            raise ValueError("Expected a TrueType font")
                    font = fonts.sideload_ttf(path, 1)
                if not math.isfinite(font.measurements.cap_height) or font.measurements.cap_height <= 0:
                    raise ValueError("Invalid cap height")
            except Exception as error:  # Both parsers accept external binary font data.
                raise CadError("cad.font_invalid") from error
            self.loaded[key] = font

    def get_font(self, font_face):
        return self.loaded[font_key(font_face.filename)]

    def _missing(self, key, character):
        code = ord(character)
        if (key, code) in self.verified:
            return False
        font = self.loaded[key]
        if isinstance(font, _ExplicitShapeFont):
            if code not in font.shapes.shapes:
                return True
            try:
                # Render without GlyphCache's substitute box and check nested shapes too.
                path = Path()
                shapefile.ShapeRenderer(path, font.shapes.get_codes).render(code)
                if not len(path) and character != " ":
                    return True
            except (shapefile.ShapeFileException, IndexError, ValueError, ArithmeticError, RecursionError):
                return True
        else:
            cache = font.glyph_cache
            name = cache.cmap.get(code)
            if not name or name == ".notdef" or name not in cache.glyph_set:
                return True
            try:
                if character != " " and not len(cache.get_glyph_path(character)):
                    return True
            except (KeyError, ValueError, RuntimeError, ArithmeticError, RecursionError):
                return True
        self.verified.add((key, code))
        return False

    def issue(self, drawing, entity):
        kind = entity.dxftype()
        style_name = entity.dxf.get("style", "Standard")
        style = drawing.styles.get(style_name) if drawing.styles.has_entry(style_name) else None
        declaration = style.dxf.font if style else ""
        key = font_key(declaration)
        if key not in self.loaded:
            return "cad.font", declaration or style_name
        if style.dxf.bigfont or style.is_vertical_stacked or not entity.dxf.extrusion.isclose((0, 0, 1)):
            return "cad.font_text", style_name
        if kind == "MTEXT":
            columns = entity.columns
            # Recent DWGs also store a column record for single, ordinary labels.
            if (has_inline_formatting_codes(entity.text) or style.dxf.width != 1 or style.dxf.oblique
                    or (columns and (columns.column_type != ColumnType.NONE or columns.count != 1
                                     or columns.linked_handles or columns.linked_columns
                                     or any(char.isspace() for char in entity.text)))):
                return "cad.font_text", style_name
        text = plain_text(entity.dxf.tag) if kind == "ATTDEF" else entity.plain_text()
        if len(text) > 4000 or any(c != "\n" and (unicodedata.category(c)[0] in "MC"
                                                   or unicodedata.bidirectional(c) in {"R", "AL", "AN"})
                                    for c in text):
            return "cad.font_text", style_name
        for character in dict.fromkeys(text):
            if character != "\n" and self._missing(key, character):
                return "cad.font_glyph", f"U+{ord(character):04X} · {declaration}"
        return None


class ExplicitTextContext(RenderContext):
    def __init__(self, drawing, selected, **options):
        self.selected = selected
        super().__init__(drawing, **options)

    def add_text_style(self, style):
        key = font_key(style.dxf.font)
        if key in self.selected.loaded:
            self.fonts[style.dxf.name.lower()] = fonts.FontFace(filename=key)
