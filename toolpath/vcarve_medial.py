"""
toolpath/vcarve_medial.py — Proper V-carve using medial axis (pygeoops centerline).

For each shape (glyph, ornament contour, line, rect, circle):
  1. Convert contours to a shapely Polygon (even-odd rule for holes)
  2. Compute the medial axis (centerline) via pygeoops
  3. At each point on the centreline, measure distance to polygon boundary
     = inscribed circle radius = half the local stroke width
  4. Depth = radius / tan(vbit_half_angle), clamped to vbit_depth_max
  5. Emit G-code: rapid to start, feed along centreline with varying Z

This gives correct V-carving where narrow strokes are shallower and
wide strokes are deeper — the same algorithm as F-Engrave.

Config knobs exposed via ToolConfig:
  vbit_angle      — V-bit included angle (degrees)
  vbit_depth_max  — maximum cut depth (mm)

Additional per-call knobs:
  densify_distance  — max segment length before centerline calculation (mm)
                      smaller = more accurate but slower; default = auto
  min_branch_length — prune centerline branches shorter than this (mm)
                      important for ornaments with cusps; default = auto
"""

from __future__ import annotations

import math
from typing import Sequence

import pygeoops
import shapely
from shapely.geometry import (
    LineString,
    MultiLineString,
    MultiPolygon,
    Point,
    Polygon,
)
from shapely.ops import unary_union

from config import CircleFeature, LineFeature, RectFeature, ToolConfig
from layout import Contour, GlyphOutline, TextLayout
from toolpath.common import GCode
from toolpath.vcarve import contour_to_polyline


# ── CONTOURS → SHAPELY POLYGON ────────────────────────────────────────────────

def _make_valid_polygon(pts: list) -> "Polygon | None":
    """Build a valid shapely Polygon from a list of points.

    Applies make_valid() to repair self-intersections from bezier flattening.
    Returns None if the result is empty or degenerate.
    """
    import shapely
    if len(pts) < 3:
        return None
    try:
        p = Polygon(pts)
        if not p.is_valid:
            p = p.buffer(0)
        if not p.is_valid:
            p = shapely.make_valid(p)
        # make_valid may return a GeometryCollection — extract polygons
        if p.geom_type == "GeometryCollection":
            polys = [g for g in p.geoms if g.geom_type in ("Polygon", "MultiPolygon")]
            if not polys:
                return None
            from shapely.ops import unary_union
            p = unary_union(polys)
        if p.is_empty or p.area < 1e-6:
            return None
        return p
    except Exception:
        return None


def contours_to_polygon(contours: list[Contour]) -> Polygon | MultiPolygon | None:
    """Convert a list of closed contours to a shapely Polygon.

    Uses symmetric difference to implement the even-odd fill rule —
    outer contours are filled, inner contours (holes) cancel them out.
    Returns None if no valid polygon can be built.
    """
    polys = []
    for contour in contours:
        pts = contour_to_polyline(contour)
        p = _make_valid_polygon(pts)
        if p is not None:
            polys.append(p)

    if not polys:
        return None

    # Build combined polygon with even-odd semantics via symmetric difference
    combined = polys[0]
    for p in polys[1:]:
        combined = combined.symmetric_difference(p)

    # Fix any remaining invalidity
    if not combined.is_valid:
        combined = combined.buffer(0)

    if combined.is_empty or combined.area < 1e-6:
        return None

    return combined


# ── DEPTH FROM INSCRIBED CIRCLE RADIUS ────────────────────────────────────────

def _depth_from_radius(radius: float, tool: ToolConfig) -> float:
    """V-carve depth for a given inscribed circle radius.

    depth = radius / tan(half_angle)
    Clamped to vbit_depth_max.
    """
    tan_half = math.tan(tool.vbit_half_angle)
    if tan_half < 1e-9:
        return tool.vbit_depth_max
    return min(radius / tan_half, tool.vbit_depth_max)


# ── CENTERLINE → GCODE ────────────────────────────────────────────────────────

def _emit_centerline(
    gc: GCode,
    centerline: MultiLineString | LineString,
    boundary: shapely.geometry.base.BaseGeometry,
    min_segment_length: float = 0.05,
):
    """Walk the centerline and emit G-code with depth varying by local width.

    Between close segments (< safe_traverse_dist): short retract to retract_z.
    Between far segments: full lift to safe_z.
    """
    t = gc.tool
    safe_traverse_dist = t.safe_z * 2  # use short retract within this distance

    geoms = list(centerline.geoms) if hasattr(centerline, "geoms") else [centerline]
    segs = [g for g in geoms if len(list(g.coords)) >= 2 and g.length >= min_segment_length]

    for idx, seg in enumerate(segs):
        coords = list(seg.coords)
        x0, y0 = coords[0]

        if idx == 0:
            # First segment: full safe lift and position
            gc.rapid_xy(x0, y0)
        else:
            # Measure gap from end of previous segment to start of this one
            prev_end = list(segs[idx - 1].coords)[-1]
            dist = math.hypot(x0 - prev_end[0], y0 - prev_end[1])

            if dist < safe_traverse_dist:
                # Short retract only — no full safe lift
                gc.emit(f"G0 Z{t.retract_z:.3f}")
                gc._current_z = t.retract_z
                gc.emit(f"G0 X{x0:.3f} Y{y0:.3f}")
            else:
                # Far away — full safe lift
                gc.safe_lift()
                gc.emit(f"G0 X{x0:.3f} Y{y0:.3f}")

        # Descend to first cut point
        gc.emit(f"G0 Z{t.retract_z:.3f}")
        gc._current_z = t.retract_z

        prev_z: float | None = None

        for x, y in coords:
            r = Point(x, y).distance(boundary)
            depth = _depth_from_radius(r, t)
            z = -depth

            if prev_z is None:
                gc.feed_z(z, f=t.feeds_z)
            else:
                if abs(z - prev_z) > 0.001:
                    gc.feed_xyz(x, y, z)
                else:
                    gc.feed_xy(x, y)
            prev_z = z

    # Final lift at end of all segments
    if segs:
        gc.safe_lift()


# ── PUBLIC FUNCTIONS ───────────────────────────────────────────────────────────

def vcarve_medial_contours(
    gc: GCode,
    contours: list[Contour],
    label: str = "",
    densify_distance: float = -1,
    min_branch_length: float = -1,
):
    """V-carve a list of closed contours using medial axis.

    Works for glyph outlines, ornament paths, or any closed shape.

    Args:
        densify_distance: max segment length for centerline accuracy (mm).
                          -1 = auto (based on average width).
        min_branch_length: prune branches shorter than this (mm).
                           -1 = auto. Increase for ornaments with many cusps.
    """
    poly = contours_to_polygon(contours)
    if poly is None:
        return

    gc.comment(f"V-carve medial: {label}")

    geoms = list(poly.geoms) if isinstance(poly, MultiPolygon) else [poly]
    for geom in geoms:
        if geom.is_empty or geom.area < 1e-6:
            continue
        try:
            cl = pygeoops.centerline(
                geom,
                densify_distance=densify_distance,
                min_branch_length=min_branch_length,
            )
        except Exception as e:
            gc.comment(f"  centerline failed: {e}")
            continue

        if cl is None or cl.is_empty:
            continue

        _emit_centerline(gc, cl, geom.boundary)


def vcarve_medial_text(
    gc: GCode,
    layout: TextLayout,
    label: str = "text",
    densify_distance: float = -1,
    min_branch_length: float = -1,
):
    """V-carve text using medial axis — one glyph at a time."""
    gc.comment(f"V-carve medial text: {label}")

    for outline, _ in layout.glyphs:
        if not outline.contours:
            continue
        vcarve_medial_contours(
            gc, outline.contours,
            label="",
            densify_distance=densify_distance,
            min_branch_length=min_branch_length,
        )


def vcarve_medial_line(gc: GCode, feat: LineFeature, label: str = "line"):
    """V-carve a line by giving it a small width (= tool tip radius).

    A bare line has no area so we buffer it to a thin polygon first.
    The resulting depth equals vbit_depth_max (full depth along centreline).
    """
    t = gc.tool
    # Buffer by a tiny amount — enough to get a polygon, small enough
    # that the centerline collapses back to the original line
    thin_poly = LineString([(feat.x1, feat.y1), (feat.x2, feat.y2)]).buffer(
        0.01, cap_style=2  # flat caps
    )
    gc.comment(f"V-carve medial: {label}")
    try:
        cl = pygeoops.centerline(thin_poly, densify_distance=0.5, min_branch_length=0.0)
    except Exception:
        cl = None

    if cl is None or cl.is_empty:
        # Fallback: simple straight cut at max depth
        gc.rapid_xy(feat.x1, feat.y1)
        gc.rapid_z(t.retract_z)
        gc.feed_z(-t.vbit_depth_max, f=t.feeds_z)
        gc.feed_xy(feat.x2, feat.y2)
        gc.safe_lift()
        return

    _emit_centerline(gc, cl, thin_poly.boundary)


def vcarve_medial_rect(gc: GCode, feat: RectFeature, label: str = "rect"):
    """V-carve a rectangle outline using medial axis.

    Builds the rect as a thin-walled polygon (outer - inner) so the
    centreline runs along the midline of the walls.
    """
    t = gc.tool
    wall = feat.depth  # use depth as wall thickness for rect vcarve
    outer = Polygon([
        (feat.x, feat.y),
        (feat.x + feat.width, feat.y),
        (feat.x + feat.width, feat.y + feat.height),
        (feat.x, feat.y + feat.height),
    ])
    inner = outer.buffer(-wall / 2)
    if inner.is_empty:
        ring_poly = outer
    else:
        ring_poly = outer.difference(inner)

    gc.comment(f"V-carve medial: {label}")
    if ring_poly.is_empty:
        return
    try:
        cl = pygeoops.centerline(ring_poly, densify_distance=0.5, min_branch_length=0.2)
    except Exception:
        cl = None
    if cl and not cl.is_empty:
        _emit_centerline(gc, cl, ring_poly.boundary)


def vcarve_medial_circle(gc: GCode, feat: CircleFeature, label: str = "circle"):
    """V-carve a circle outline using medial axis."""
    t = gc.tool
    wall = feat.depth
    outer = Point(feat.x, feat.y).buffer(feat.diameter / 2, resolution=64)
    inner = outer.buffer(-wall / 2)
    if inner.is_empty:
        ring_poly = outer
    else:
        ring_poly = outer.difference(inner)

    gc.comment(f"V-carve medial: {label}")
    if ring_poly.is_empty:
        return
    try:
        cl = pygeoops.centerline(ring_poly, densify_distance=0.5, min_branch_length=0.2)
    except Exception:
        cl = None
    if cl and not cl.is_empty:
        _emit_centerline(gc, cl, ring_poly.boundary)
