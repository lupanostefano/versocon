"""Inspect and render basic CAD geometry inside the bounded worker."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re

import ezdxf
from ezdxf.addons import acadctb
from ezdxf.addons.drawing import layout
from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration, ImagePolicy, ProxyGraphicPolicy
from ezdxf.addons.drawing.pymupdf import MM_TO_POINTS, PyMuPdfBackend
from ezdxf.math import Vec3

from converters.cad import MAX_ENTITIES, PAPERS, CadError, DrawingSheet, _decoder_output, _run
from converters.cad_fonts import ExplicitFonts, ExplicitTextContext
from converters.cad_hatch import hatch_paths
from converters.cad_plot import SheetFrontend, paper_geometry, render_pdf

_TEXT = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}
_GRAPHICS = {"LINE", "ARC", "CIRCLE", "LWPOLYLINE", "POLYLINE", "SOLID"}
_CONFIG = Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.COLOR,
                        image_policy=ImagePolicy.RECT, proxy_graphic_policy=ProxyGraphicPolicy.IGNORE,
                        min_dash_length=0.0)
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
    interchange = work
    if os.name == "nt":
        from converters.cad_windows import decoder_sandbox

        interchange = work / "interchange"
        interchange.mkdir()
        (work / "drawing.dwg").replace(interchange / "drawing.dwg")
        with decoder_sandbox(engine, interchange) as (isolated_engine, launch):
            for command, output in _decoder_commands(isolated_engine, interchange):
                with launch(command) as poll:
                    _decoder_output(poll, output)
            # Validate both after the last process exits; the reader shares this directory.
            for _, output in _decoder_commands(isolated_engine, interchange):
                _decoder_output(lambda: 0, output)
    else:
        for command, output in _decoder_commands(engine, interchange):
            _run(command, interchange, output)
    return _load_interchange(interchange)


def _decoder_commands(engine: Path, work: Path):
    dxf = work / "drawing.dxf"
    records = work / "drawing.json"
    return (([str(engine), "-o", dxf.name, "drawing.dwg"], dxf),
            ([str(engine.with_name("dwgread" + engine.suffix)), "-O", "JSON",
              "-o", records.name, "drawing.dwg"], records))


def _load_interchange(work: Path):
    dxf = work / "drawing.dxf"
    records_path = work / "drawing.json"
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
    spaces = {space.block_record_handle: space for space in drawing.blocks}
    for record in raw.values():
        if record.get("object") != "SORTENTSTABLE":
            continue
        references = record.get("ents", ())
        if not references:
            continue
        space = spaces.get(f"{record['block_owner'][-1]:X}")
        if space is None:
            raise CadError("cad.invalid")
        known_handles = {entity.dxf.handle for entity in space}
        order = [(f"{entity[-1]:X}", f"{sort[-1]:X}")
                 for entity, sort in zip(references, record.get("sort_ents", ()), strict=True)]
        if any(handle not in known_handles for handle, _ in order):
            raise CadError("cad.invalid")
        space.set_redraw_order(order)
    return drawing


def _supported_viewport(drawing, entity):
    flags = entity.dxf.flags
    unproved = 0x0001 | 0x0002 | 0x0004 | 0x0008 | 0x0800 | 0x10000
    dimensions = entity.dxf.width, entity.dxf.height, entity.dxf.view_height
    coords = (*entity.dxf.center, *entity.dxf.view_center_point, *entity.dxf.view_target_point)
    return (
        not flags & unproved
        and entity.is_top_view
        and entity.dxf.render_mode in (0, 1)
        and not entity.dxf.view_twist_angle
        and not entity.dxf.get("plot_style_name")
        and all(math.isfinite(v) and abs(v) <= 1e9 for v in (*dimensions, *coords))
        and min(dimensions) > 0
        and 1e-4 <= entity.get_scale() <= 1000
        and not any(layer.get_vp_overrides().has_overrides(entity.dxf.handle) for layer in drawing.layers)
    )


def _supported_linetype(drawing, entity, name):
    if name.casefold() == "continuous":
        return True
    if entity.dxftype() != "LINE" or name not in drawing.linetypes:
        return False
    pattern = drawing.linetypes.get(name).pattern_tags
    elements = [tag.value for tag in pattern.tags if tag.code == 49]
    scale = entity.dxf.ltscale * drawing.header.get("$LTSCALE", 1.0)
    return (not pattern.is_complex_type() and 2 <= len(elements) <= 16 and len(elements) % 2 == 0
            and math.isfinite(scale) and scale > 0
            and all(math.isfinite(value) and (value < 0 if i % 2 else value > 0)
                    for i, value in enumerate(elements)))


def _drawable(drawing, space, issues, selected):
    """Walk only entities reachable from a layout, never opening CAD resources."""
    walked = 0
    viewports = []

    def check(entities, parent_layer="", stack=(), frozen=frozenset()):
        nonlocal walked
        for entity in entities:
            walked += 1
            if walked > MAX_ENTITIES or len(stack) > 12:
                raise CadError("cad.limit")
            kind = entity.dxftype()
            name = entity.dxf.get("layer", "0")
            if name == "0" and parent_layer:
                name = parent_layer
            if kind == "VIEWPORT" and (entity.dxf.status in (0, 1) or entity.dxf.flags & 0x20000):
                continue
            if not drawing.layers.has_entry(name):
                issues.add(("cad.layer", name))
                continue
            layer = drawing.layers.get(name)
            if kind != "VIEWPORT" and (layer.is_off() or layer.is_frozen() or
                                       not layer.dxf.plot or entity.dxf.get("invisible", 0)
                                       or name.casefold() in frozen):
                continue
            if kind in _TEXT:
                if issue := selected.issue(drawing, entity):
                    issues.add(issue)
            elif kind == "HATCH":
                if hatch_paths(entity) is None:
                    issues.add(("cad.primitive", kind))
            elif kind in {"IMAGE", "DGNUNDERLAY", "DWFUNDERLAY", "PDFUNDERLAY", "OLE2FRAME"}:
                issues.add(("cad.reference", kind))
            elif kind == "INSERT":
                block_name = entity.dxf.name
                block = drawing.blocks.get(block_name)
                if block is None or block.block.is_xref or block.block.is_xref_overlay:
                    issues.add(("cad.reference", block_name))
                elif block_name.casefold() in stack:
                    issues.add(("cad.primitive", kind))
                elif entity.mcount != 1 or any(block.get_redraw_order()):
                    issues.add(("cad.primitive", kind))
                else:
                    check(entity.attribs, name, stack, frozen)
                    check(block, name, (*stack, block_name.casefold()), frozen)
            elif kind == "VIEWPORT":
                if (entity.dxf.id <= 1 or entity.dxf.status < 0 or layer.is_off() or layer.is_frozen()
                        or not _supported_viewport(drawing, entity)):
                    issues.add(("cad.viewport", str(entity.dxf.id)))
                viewports.append(entity)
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
                if not _supported_linetype(drawing, entity, linetype):
                    issues.add(("cad.linetype", linetype))

    check(space)
    if not space.is_modelspace:
        for frozen in {frozenset(name.casefold() for name in vp.frozen_layers) for vp in viewports}:
            check(drawing.modelspace(), frozen=frozen)


def _make_pdf(drawing, space, width: float, height: float, issues, selected) -> bytes | None:
    model = space.is_modelspace
    flags = space.plot_layout_flags
    recording = PyMuPdfBackend()
    ctx = ExplicitTextContext(drawing, selected, ctb=acadctb.new_ctb(), export_mode=True)
    frontend = SheetFrontend(ctx, recording, _CONFIG, paper_linetype=bool(drawing.header.get("$PSLTSCALE", 1)),
                             hairlines=not model and not flags & space.PRINT_LINEWEIGHTS, text_renderer=selected)
    if not model and flags & space.DRAW_VIEWPORTS_FIRST:
        frontend.draw_layout(space, finalize=False, filter_func=lambda entity: entity.dxftype() == "VIEWPORT")
        frontend.draw_layout(space, filter_func=lambda entity: entity.dxftype() != "VIEWPORT")
    else:
        frontend.draw_layout(space)
    if frontend.skipped:
        issues.update(frontend.skipped)
        return None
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
        page, settings, transform = paper_geometry(space, width, height, bounds)
        corners = tuple(transform.transform_vertices(bounds.rect_vertices()))
        xs, ys = [point.x for point in corners], [point.y for point in corners]
        top, right, bottom, left = (n * MM_TO_POINTS for n in page.margins_in_mm)
        if (max(xs) < left or min(xs) > width * MM_TO_POINTS - right
                or max(ys) < top or min(ys) > height * MM_TO_POINTS - bottom):
            return None
    return render_pdf(player, page, settings, transform, frontend.viewport_clips, printable=not model)


def _sheets(drawing, paper: str, selected=None) -> list[DrawingSheet]:
    if selected is None:
        selected = ExplicitFonts()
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
                     and max(width, height) <= 1500 and min(numeric[4:8]) >= 0
                     and width > plot.left_margin + plot.right_margin and height > plot.top_margin + plot.bottom_margin
                     and 1e-6 <= numerator / denominator <= 1000)
            scale = f"{numerator:g}:{denominator:g}" if valid else ""
            centered = bool(plot.plot_layout_flags & space.PLOT_CENTERED)
            verified_mode = (plot.plot_type == 1 and centered) or (plot.plot_type == 5 and not centered)
            if (not valid or plot.plot_paper_units not in (0, 1) or plot.plot_rotation not in range(4)
                    or not verified_mode or plot.plot_layout_flags & (space.PLOT_HIDDEN | space.SCALE_LINEWEIGHTS)
                    or (plot.plot_layout_flags & space.USE_STANDARD_SCALE and plot.standard_scale_type == 0)):
                issues.add(("cad.plot", ""))
            if not valid:
                width, height = 0, 0
            elif plot.plot_rotation in (1, 3):
                width, height = height, width
        if space.get_plot_style_filename():
            issues.add(("cad.style", space.get_plot_style_filename()))
        _drawable(drawing, space, issues, selected)
        output = None if issues else _make_pdf(drawing, space, width, height, issues, selected)
        if not issues and output is None:
            issues.add(("cad.bounds", ""))
        sheets.append(DrawingSheet(space.name, paper if model else "", width, height, scale, tuple(sorted(issues)), output))
        if len(sheets) >= 20:
            raise CadError("cad.limit")
    return sheets
