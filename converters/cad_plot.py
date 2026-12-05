"""Draw supported CAD sheets at their physical PDF dimensions."""
from __future__ import annotations

import math

import pymupdf
from ezdxf.addons.drawing import layout
from ezdxf.addons.drawing.frontend import UniversalFrontend
from ezdxf.addons.drawing.pipeline import BackendStage2d, ClippingStage2d, LinetypeStage2d, RenderPipeline2d
from ezdxf.addons.drawing.pymupdf import MM_TO_POINTS, PyMuPdfRenderBackend, alpha_to_opacity
from ezdxf.enums import TextEntityAlignment
from ezdxf.math import Matrix44, Vec2
from ezdxf.render import hatching

from converters.cad import CadError
from converters.cad_hatch import MIN_SPACING, hatch_paths


class _PlotLinetypes(LinetypeStage2d):
    remaining = 200_000

    def draw_line(self, start, end, properties):
        if len(properties.linetype_pattern) < 2:
            super().draw_line(start, end, properties)
            return
        start, end = Vec2(start), Vec2(end)
        length = (end - start).magnitude
        pattern = self.pattern(properties)
        period = sum(pattern)
        if not math.isfinite(length) or not math.isfinite(period) or period <= 0:
            raise CadError("cad.bounds")
        repeats = math.floor(length / period)
        if repeats == 0:
            self.next_stage.draw_line(start, end, properties)
            return
        self.remaining -= repeats * (len(pattern) // 2) + 1
        if self.remaining < 0:
            raise CadError("cad.limit")
        # AutoCAD balances the outer dashes, including when a viewport later cuts them.
        end_dash = (length - repeats * period + pattern[0]) / 2
        direction = (end - start) / length
        strokes = [(start, start + direction * end_dash)]
        position = end_dash
        for repeat in range(repeats):
            for index, step in enumerate(pattern[1:], 1):
                if index % 2 == 0:
                    strokes.append((start + direction * position,
                                    start + direction * (position + step)))
                position += step
            start_dash = start + direction * position
            position += pattern[0]
            finish = end if repeat == repeats - 1 else start + direction * position
            strokes.append((start_dash, finish))
        self.next_stage.draw_solid_lines(strokes, properties)


class _PlotPipeline(RenderPipeline2d):
    def __init__(self, backend, paper_linetype):
        self.paper_linetype = paper_linetype
        super().__init__(backend)

    def build_render_pipeline(self):
        destination = BackendStage2d(self.backend, converter=self.get_backend_properties)
        clip = ClippingStage2d(self.config, self.clipping_portal, next_stage=destination)
        return _PlotLinetypes(self.config, self.get_vp_ltype_scale, next_stage=clip)

    def get_vp_ltype_scale(self):
        return super().get_vp_ltype_scale() if self.paper_linetype else 1.0


class SheetFrontend(UniversalFrontend):
    def __init__(self, context, recording, config, *, paper_linetype, hairlines, text_renderer):
        self.recording = recording
        self.hairlines = hairlines
        self.viewport_clips = []
        self.skipped = set()
        self.hatch_budget = 50_000
        super().__init__(context, _PlotPipeline(recording, paper_linetype), config)
        self.pipeline.text_engine = text_renderer

    def draw_text_entity_2d(self, entity, properties):
        face = self.get_font_face(properties)
        if (entity.get_align_enum() == TextEntityAlignment.MIDDLE and face.filename.endswith(".shx")
                and entity.dxf.hasattr("insert") and entity.dxf.hasattr("align_point")):
            entity = entity.copy()
            entity.dxf.halign = 0
            entity.dxf.valign = 0
        super().draw_text_entity_2d(entity, properties)

    def draw_complex_mtext(self, entity, properties):
        # Preflight admits only the single-word, unformatted label with a
        # redundant one-column record. Use the same explicit font for sizing.
        self.draw_simple_mtext(entity, properties)

    def draw_hatch_entity(self, entity, properties, *, loops=None):
        paths = hatch_paths(entity)
        if paths is None:
            self.skipped.add(("cad.primitive", "HATCH"))
            return
        lines = []
        for baseline in hatching.pattern_baselines(entity, min_hatch_line_distance=MIN_SPACING):
            for line in hatching.hatch_paths(baseline, paths):
                self.hatch_budget -= 1
                if self.hatch_budget < 0:
                    raise CadError("cad.limit")
                lines.append((line.start, line.end))
        if lines:
            self.pipeline.draw_solid_lines(lines, properties)

    def override_properties(self, entity, properties):
        if self.hairlines or properties.lineweight == .01 or entity.dxftype() == "VIEWPORT":
            properties.lineweight = 0.0

    def skip_entity(self, entity, message):
        if message != "invisible":
            self.skipped.add(("cad.primitive", entity.dxftype()))

    def draw_viewport(self, viewport):
        if viewport.dxf.status <= 1 or viewport.dxf.flags & 0x20000:
            return
        first = len(self.recording.records)
        # Sort the model by its saved draw order before drawing it through this window.
        if not self.pipeline.enter_viewport(viewport):
            self.skipped.add(("cad.viewport", str(viewport.dxf.id)))
            return
        try:
            self.pipeline.draw_entities(self.ctx.from_viewport(viewport),
                                        viewport.doc.modelspace().entities_in_redraw_order())
        finally:
            self.pipeline.exit_viewport()
        corners = viewport.clipping_rect_corners()
        stop = len(self.recording.records)
        if first < stop:
            self.viewport_clips.append((first, stop, corners))
        layer = viewport.doc.layers.get(viewport.dxf.layer)
        if layer.dxf.plot and layer.dxf.name.casefold() != "defpoints":
            properties = self.ctx.resolve_all(viewport)
            self.exec_property_override(viewport, properties)
            self.pipeline.draw_solid_lines(list(zip(corners, corners[1:] + corners[:1], strict=True)), properties)


class _SheetBackend(PyMuPdfRenderBackend):
    viewport_clip = None
    background_drawn = False

    def set_background(self, color):
        if not self.background_drawn:
            super().set_background(color)
            self.background_drawn = True
        if self.viewport_clip:
            left, bottom, width, height = self.viewport_clip
            self.content_shape.totalcont += f"q {left:.8f} {bottom:.8f} {width:.8f} {height:.8f} re W n\n"

    def finalize(self):
        if self.viewport_clip:
            self.content_shape.totalcont += "Q\n"
        super().finalize()

    def finish_line(self, shape, properties, close):
        if properties.lineweight != 0:
            super().finish_line(shape, properties, close)
        elif shape.draw_cont:
            # Keep the stroke color for a device hairline.
            shape.draw_cont += "0 w\n"
            shape.finish(width=1, color=self.resolve_color(properties.color), lineJoin=1, lineCap=1,
                         closePath=close, oc=self.get_optional_content_group(properties.layer),
                         stroke_opacity=alpha_to_opacity(properties.color[7:9]))


def paper_geometry(space, width, height, bounds):
    plot = space.dxf_layout.dxf
    rotation = plot.plot_rotation
    original_width, original_height = plot.paper_width, plot.paper_height
    units = 25.4 if plot.plot_paper_units == 0 else 1.0
    scale = units * plot.scale_numerator / plot.scale_denominator
    margins = (plot.top_margin, plot.right_margin, plot.bottom_margin, plot.left_margin)
    margins = margins[rotation:] + margins[:rotation]
    page = layout.Page(width, height, units=layout.Units.mm, margins=layout.Margins(*margins))
    lower, upper = space.get_paper_limits()
    already_oriented = rotation in (1, 3) and abs(width - height) >= .1 and all(
        abs((end - start) * units - dimension) < .1
        for start, end, dimension in ((lower.x, upper.x, width), (lower.y, upper.y, height))
    )
    if plot.plot_type == 1:  # centered extents
        settings = layout.Settings(fit_page=False, scale=scale, content_rotation=0 if already_oriented else rotation * 90,
                                   output_coordinate_space=max(width, height) * MM_TO_POINTS)
        return page, settings, layout.Layout(bounds, flip_y=True).get_placement_matrix(
            page, settings=settings, top_origin=True,
        )
    left = plot.left_margin + plot.plot_origin_x_offset
    bottom = plot.bottom_margin + plot.plot_origin_y_offset
    shifts = ((0, 0), (original_height, 0), (original_width, original_height), (0, original_width))
    shift_x, shift_y = shifts[rotation]
    if already_oriented:
        left, bottom = -lower.x * units, -lower.y * units
        rotation = shift_x = shift_y = 0
    settings = layout.Settings(output_coordinate_space=max(width, height) * MM_TO_POINTS)
    transform = (
        Matrix44.scale(scale, scale, 1)
        @ Matrix44.translate(left, bottom, 0)
        @ Matrix44.z_rotate(rotation * math.pi / 2)
        @ Matrix44.translate(shift_x, shift_y, 0)
        @ Matrix44.scale(MM_TO_POINTS, -MM_TO_POINTS, 1)
        @ Matrix44.translate(0, height * MM_TO_POINTS, 0)
    )
    return page, settings, transform


def render_pdf(player, page, settings, transform, clips, *, printable):
    player.transform(transform)
    backend = _SheetBackend(page, settings)
    height_pt = page.height_in_mm * MM_TO_POINTS
    try:
        backend.page_width_in_pt = page.width_in_mm * MM_TO_POINTS
        backend.page_height_in_pt = height_pt
        backend.page.set_mediabox(pymupdf.Rect(0, 0, backend.page_width_in_pt, height_pt))
        backend.content_shape = backend.page.new_shape()
        records = player.records
        position = 0
        for start, stop, corners in clips:
            if position < start:
                backend.viewport_clip = None
                player.records = records[position:start]
                player.replay(backend)
            points = tuple(transform.transform_vertices(corners))
            xs, ys = [p.x for p in points], [p.y for p in points]
            backend.viewport_clip = min(xs), height_pt - max(ys), max(xs) - min(xs), max(ys) - min(ys)
            player.records = records[start:stop]
            player.replay(backend)
            position = stop
        if position < len(records):
            backend.viewport_clip = None
            player.records = records[position:]
            player.replay(backend)
        if printable:
            top, right, bottom, left = (n * MM_TO_POINTS for n in page.margins_in_mm)
            width = backend.page_width_in_pt - left - right
            height = height_pt - top - bottom
            streams = backend.page.get_contents()
            if streams:
                first, last = streams[0], streams[-1]
                prefix = f"q {left:.8f} {bottom:.8f} {width:.8f} {height:.8f} re W n\n".encode("ascii")
                backend.doc.update_stream(first, prefix + backend.doc.xref_stream(first))
                backend.doc.update_stream(last, backend.doc.xref_stream(last) + b"\nQ\n")
        return backend.get_pdf_bytes()
    finally:
        player.records = records
        backend.doc.close()
