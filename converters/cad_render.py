"""Inspect and render basic CAD geometry inside the bounded worker."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re

import ezdxf
from ezdxf.addons import acadctb
from ezdxf.addons.drawing import Frontend, RenderContext, layout
from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration, ImagePolicy, ProxyGraphicPolicy
from ezdxf.addons.drawing.pymupdf import MM_TO_POINTS, PyMuPdfBackend, PyMuPdfRenderBackend, alpha_to_opacity
from ezdxf.math import Matrix44, Vec3
import pymupdf

from converters.cad import MAX_ENTITIES, PAPERS, CadError, DrawingSheet, _run

_TEXT = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}
_GRAPHICS = {"LINE", "ARC", "CIRCLE", "LWPOLYLINE", "POLYLINE", "SOLID"}
_CONFIG = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.COLOR,
                        image_policy=ImagePolicy.RECT, proxy_graphic_policy=ProxyGraphicPolicy.IGNORE)
_NATIVE_NONFINITE = re.compile(r'"(?:[^"\\]|\\.)*"|(?<![\w.+-])-?nan(?![\w.+-])')



def _native_records(path: Path) -> dict[str, dict]:
    # LibreDWG can emit bare lower-case nan in unused metadata.
    text = _NATIVE_NONFINITE.sub(lambda match: match[0] if match[0].startswith('"') else "null",
                                  path.read_text(encoding="utf-8"))
    objects = json.loads(text)["OBJECTS"]
    if len(objects) > MAX_ENTITIES:
        raise CadError("cad.limit")
    return {f"{entry['handle'][-1]:X}": entry for entry in objects if entry.get("handle")}


def _decode(engine: Path, work: Path):
    dxf = work / "drawing.dxf"
    records_path = work / "drawing.json"
    _run([str(engine), "-o", dxf.name, "drawing.dwg"], work, dxf)
    _run([str(engine.with_name("dwgread" + engine.suffix)), "-O", "JSON",
          "-o", records_path.name, "drawing.dwg"], work, records_path)
    raw = _native_records(records_path)
    drawing = ezdxf.readfile(dxf)
    if len(drawing.entitydb) > MAX_ENTITIES:
        raise CadError("cad.limit")
    for layer in drawing.layers:
        native = raw.get(layer.dxf.handle)
        if native is None and layer.dxf.name.casefold() == "defpoints" and not layer.dxf.plot:
            continue
        if not native or native.get("object") != "LAYER" or native.get("name", "").casefold() != layer.dxf.name.casefold():
            raise CadError("cad.invalid")
        flags = native["flag0"]
        (layer.off if flags & 2 else layer.on)()
        (layer.freeze if flags & 1 else layer.thaw)()
        layer.dxf.plot = int(bool(flags & 16))
    for entity in drawing.entitydb.values():
        if entity.is_supported_dxf_attrib("lineweight") and entity.dxf.get("lineweight") == 0:
            if raw.get(entity.dxf.handle, {}).get("linewt") == 28:
                entity.dxf.lineweight = -3
    audit = drawing.audit()
    if audit.errors:
        raise CadError("cad.invalid")
    return drawing


def _drawable(drawing, space, issues):
    """Walk only entities reachable from a layout, never opening CAD resources."""
    walked = 0
    inspect_model = False

    def check(entities, parent_layers=(), stack=()):
        nonlocal walked, inspect_model
        for entity in entities:
            walked += 1
            if walked > MAX_ENTITIES or len(stack) > 12:
                raise CadError("cad.limit")
            kind = entity.dxftype()
            name = entity.dxf.get("layer", "0")
            if name == "0" and parent_layers:
                name = parent_layers[-1]
            if kind == "VIEWPORT" and entity.dxf.status <= 1:
                continue
            if not drawing.layers.has_entry(name):
                issues.add(("cad.layer", name))
                continue
            layer = drawing.layers.get(name)
            if kind != "VIEWPORT" and (layer.is_off() or layer.is_frozen() or
                                       not layer.dxf.plot or entity.dxf.get("invisible", 0)):
                continue
            if kind in _TEXT:
                style = entity.dxf.get("style", "Standard")
                font = drawing.styles.get(style).dxf.font if drawing.styles.has_entry(style) else ""
                issues.add(("cad.font", font or style))
            elif kind in {"IMAGE", "DGNUNDERLAY", "DWFUNDERLAY", "PDFUNDERLAY", "OLE2FRAME"}:
                issues.add(("cad.reference", kind))
            elif kind == "INSERT":
                block_name = entity.dxf.name
                block = drawing.blocks.get(block_name)
                if block is None or block.block.is_xref or block.block.is_xref_overlay:
                    issues.add(("cad.reference", block_name))
                elif block_name.casefold() in stack:
                    issues.add(("cad.primitive", kind))
                elif entity.mcount != 1:
                    issues.add(("cad.primitive", kind))
                else:
                    check(entity.attribs, (*parent_layers, name), stack)
                    check(block, (*parent_layers, name), (*stack, block_name.casefold()))
            elif kind == "VIEWPORT":
                issues.add(("cad.viewport", str(entity.dxf.id)))
                inspect_model = True
            elif kind not in _GRAPHICS:
                issues.add(("cad.primitive", kind))
            elif (entity.dxf.get("thickness", 0) or
                  Vec3(entity.dxf.get("extrusion", (0, 0, 1))) != Vec3(0, 0, 1) or
                  (kind == "POLYLINE" and not entity.is_2d_polyline)):
                issues.add(("cad.primitive", kind))
            else:
                linetype = entity.dxf.get("linetype", "BYLAYER")
                if linetype.casefold() == "bylayer":
                    linetype = layer.dxf.linetype
                if linetype.casefold() != "continuous":
                    issues.add(("cad.linetype", linetype))

    check(space)
    if inspect_model and not space.is_modelspace:
        check(drawing.modelspace())


class _SheetFrontend(Frontend):
    def override_properties(self, entity, properties):
        if properties.lineweight == .01:
            properties.lineweight = 0.0


class _SheetBackend(PyMuPdfRenderBackend):
    def finish_line(self, shape, properties, close):
        if properties.lineweight != 0:
            super().finish_line(shape, properties, close)
        elif shape.draw_cont:
            # Shape.finish(width=0) drops the color. Emit a PDF hairline with
            # an explicit stroke color.
            shape.draw_cont += "0 w\n"
            shape.finish(width=1, color=self.resolve_color(properties.color), lineJoin=1, lineCap=1,
                         closePath=close, oc=self.get_optional_content_group(properties.layer),
                         stroke_opacity=alpha_to_opacity(properties.color[7:9]))


def _make_pdf(drawing, space, model: bool, width: float, height: float, plot) -> bytes | None:
    recording = PyMuPdfBackend()
    ctx = RenderContext(drawing, ctb=acadctb.new_ctb(), export_mode=True)
    _SheetFrontend(ctx, recording, _CONFIG).draw_layout(space)
    player = recording.player()
    bounds = player.bbox()
    if not bounds.has_data or len(player.records) > MAX_ENTITIES:
        return None
    if not all(math.isfinite(value) and abs(value) <= 1e9 for p in (bounds.extmin, bounds.extmax) for value in p):
        return None
    if model:
        page = layout.Page(width, height, units=layout.Units.mm, margins=layout.Margins.all(10))
        settings = layout.Settings(fit_page=True, output_coordinate_space=max(width, height) * MM_TO_POINTS)
        placement = layout.Layout(bounds, flip_y=True)
        transform = placement.get_placement_matrix(page, settings=settings, top_origin=True)
    else:
        page = layout.Page(width, height, units=layout.Units.mm)
        settings = layout.Settings(output_coordinate_space=max(width, height) * MM_TO_POINTS)
        unit = 25.4 if plot.plot_paper_units == 0 else 1.0
        scale = (unit * plot.scale_numerator / plot.scale_denominator)
        left, bottom = plot.left_margin + plot.plot_origin_x_offset, plot.bottom_margin + plot.plot_origin_y_offset
        corners = [(bounds.extmin.x * scale + left, bounds.extmin.y * scale + bottom),
                   (bounds.extmax.x * scale + left, bounds.extmax.y * scale + bottom)]
        if not all(plot.left_margin <= x <= width - plot.right_margin and
                   plot.bottom_margin <= y <= height - plot.top_margin for x, y in corners):
            return None
        transform = Matrix44.scale(scale * MM_TO_POINTS, -scale * MM_TO_POINTS, 1) @ Matrix44.translate(
            left * MM_TO_POINTS, (height - bottom) * MM_TO_POINTS, 0,
        )
    player.transform(transform)
    backend = _SheetBackend(page, settings)
    try:
        backend.page_width_in_pt = width * MM_TO_POINTS
        backend.page_height_in_pt = height * MM_TO_POINTS
        backend.page.set_mediabox(pymupdf.Rect(0, 0, backend.page_width_in_pt, backend.page_height_in_pt))
        backend.content_shape = backend.page.new_shape()
        player.replay(backend)
        return backend.get_pdf_bytes()
    finally:
        backend.doc.close()


def _sheets(drawing, paper: str) -> list[DrawingSheet]:
    sheets = []
    for space in drawing.layouts:
        model = space.is_modelspace
        if not model and not any(entity.dxftype() != "VIEWPORT" or entity.dxf.status > 1 for entity in space):
            continue
        plot = space.dxf_layout.dxf
        issues: set[tuple[str, str]] = set()
        if model:
            width, height = PAPERS[paper]
            scale = "fit"
        else:
            width, height = plot.paper_width, plot.paper_height
            numerator, denominator = plot.scale_numerator, plot.scale_denominator
            numeric = (width, height, numerator, denominator, plot.left_margin, plot.right_margin,
                       plot.top_margin, plot.bottom_margin, plot.plot_origin_x_offset, plot.plot_origin_y_offset)
            valid = (all(math.isfinite(x) for x in numeric) and 0 < min(width, height, numerator, denominator)
                     and max(width, height) <= 1500)
            scale = f"{numerator:g}:{denominator:g}" if valid else ""
            if (not valid or plot.plot_paper_units not in (0, 1) or plot.plot_rotation or plot.plot_type != 5
                    or plot.plot_layout_flags & (4 | 64) or (plot.plot_layout_flags & 16 and plot.standard_scale_type == 0)):
                issues.add(("cad.plot", ""))
            if not valid:
                width, height = 0, 0
            elif plot.plot_rotation in (1, 3):
                width, height = height, width
        if space.get_plot_style_filename():
            issues.add(("cad.style", space.get_plot_style_filename()))
        _drawable(drawing, space, issues)
        output = None if issues else _make_pdf(drawing, space, model, width, height, plot)
        if not issues and output is None:
            issues.add(("cad.bounds", ""))
        sheets.append(DrawingSheet(space.name, paper if model else "", width, height, scale, tuple(sorted(issues)), output))
        if len(sheets) >= 20:
            raise CadError("cad.limit")
    return sheets
