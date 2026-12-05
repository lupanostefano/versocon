"""Bounded vector hatching for closed 2D polylines."""
import math

from ezdxf.entities.boundary_paths import PolylinePath
from ezdxf.math import BoundingBox2d, Vec2
from ezdxf.render import hatching

MIN_SPACING = .01
MAX_INTERSECTIONS = 200_000


def hatch_paths(entity):
    dxf = entity.dxf
    pattern = entity.pattern
    if (dxf.solid_fill or dxf.pattern_double or dxf.hatch_style not in (0, 1)
            or not dxf.extrusion.isclose((0, 0, 1)) or not dxf.elevation.is_null
            or not pattern or not 1 <= len(pattern.lines) <= 8
            or not 1 <= len(entity.paths) <= 32):
        return None
    size = 0
    for boundary in entity.paths:
        if not isinstance(boundary, PolylinePath) or not boundary.is_closed or boundary.path_type_flags & 8:
            return None
        vertices = boundary.vertices
        size += len(vertices)
        if len(vertices) < 3 or size > 512 or any(
            not (math.isfinite(x) and math.isfinite(y) and abs(x) <= 1e9 and abs(y) <= 1e9 and abs(bulge) <= 1)
            for x, y, bulge in vertices
        ):
            return None
    paths = hatching.hatch_boundary_paths(entity)
    if not paths:
        return None
    bounds = BoundingBox2d(v for path in paths for v in path.control_vertices())
    for line in pattern.lines:
        if line.dash_length_items or not all(math.isfinite(v) and abs(v) <= 1e9
                                              for v in (line.angle, *line.base_point, *line.offset)):
            return None
        normal = Vec2.from_deg_angle(line.angle).orthogonal()
        spacing = abs(normal.dot(line.offset))
        if spacing < MIN_SPACING:
            return None
        span = abs(normal.x) * bounds.size.x + abs(normal.y) * bounds.size.y
        if (span / spacing + 2) * size * len(pattern.lines) > MAX_INTERSECTIONS:
            return None
    return paths
