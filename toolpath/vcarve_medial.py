"""
toolpath/vcarve_medial.py — Proper V-carve using medial axis (inscribed circle sweep).

For each shape (glyph, ornament contour, line, rect, circle):
  1. Convert contours to a shapely Polygon (even-odd rule for holes)
  2. Compute the medial axis via inscribed circle sweep (F-Engrave style)
  3. At each medial axis point, the inscribed circle radius = half the local
     stroke width is already known from the sweep
  4. Depth = radius / tan(vbit_half_angle), clamped to vbit_depth_max
  5. Emit G-code: rapid to start, feed along medial axis with varying Z

This gives correct V-carving where narrow strokes are shallower and
wide strokes are deeper — the same algorithm as F-Engrave.

The inscribed circle sweep algorithm:
  1. Densify the polygon boundary into evenly-spaced sample points
  2. For each boundary sample point p, find the nearest OTHER boundary point
     (excluding points within exclusion_arc arc-length of p, to avoid the
     local neighbourhood on the same contour segment)
  3. The medial axis candidate = midpoint(p, nearest_other)
  4. The inscribed circle radius = distance(p, nearest_other) / 2
  5. Only keep candidates that lie inside the polygon
  6. Split into contiguous segments and emit G-code

Config knobs exposed via ToolConfig:
  vbit_angle      — V-bit included angle (degrees)
  vbit_depth_max  — maximum cut depth (mm)

Additional per-call knobs:
  densify_distance  — step size along boundary for sweep accuracy (mm)
                      smaller = smoother curves; default = 0.1mm
  min_branch_length — minimum segment length to emit (mm); prune short stubs
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np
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


# ── INSCRIBED CIRCLE SWEEP ────────────────────────────────────────────────────

def _inscribed_circle_sweep(
    polygon: Polygon | MultiPolygon,
    step_size: float = 0.1,
    exclusion_factor: float = 4.0,
) -> list[tuple[float, float, float]]:
    """Compute medial axis via inscribed circle sweep (F-Engrave style).

    For each point on the polygon boundary, finds the nearest OTHER boundary
    point (skipping the local neighbourhood by arc-length exclusion), and
    computes the midpoint as a medial axis candidate with inscribed circle
    radius = half the distance between them.

    Args:
        polygon: A shapely Polygon or MultiPolygon.
        step_size: Step along boundary in mm. Smaller = smoother. Default 0.1.
        exclusion_factor: Arc-length exclusion = exclusion_factor × hydraulic_radius.
                          Prevents finding points on the same local stroke edge.
    Returns:
        List of (x, y, radius) tuples — medial axis points with inscribed
        circle radii. Ordered along the boundary walk.
    """
    geoms: list[Polygon] = (
        list(polygon.geoms) if isinstance(polygon, MultiPolygon) else [polygon]
    )

    result: list[tuple[float, float, float]] = []
    for geom in geoms:
        if geom.is_empty or geom.area < 1e-6:
            continue
        result.extend(_inscribed_sweep_single(geom, step_size, exclusion_factor))
    return result


def _inscribed_sweep_single(
    poly: Polygon,
    step_size: float,
    exclusion_factor: float,
) -> list[tuple[float, float, float]]:
    """Inscribed circle sweep for a single Polygon."""
    boundary = poly.boundary
    total_length = boundary.length
    if total_length < step_size * 4:
        return []

    # Hydraulic radius: area / (perimeter/2) — estimates typical half-stroke-width.
    # Used to set the arc-length exclusion window so we skip past the local edge.
    hydraulic_radius = 2.0 * poly.area / total_length
    exclusion_arc = exclusion_factor * hydraulic_radius

    # Clamp exclusion_arc to at most half the perimeter (otherwise we'd exclude everything)
    exclusion_arc = min(exclusion_arc, total_length * 0.45)

    # Sample boundary evenly at step_size intervals
    n = max(4, int(total_length / step_size))
    positions = np.linspace(0.0, total_length, n, endpoint=False)

    # Materialise all boundary sample points as Nx2 array
    boundary_pts = np.empty((n, 2), dtype=np.float64)
    for i, d in enumerate(positions):
        pt = boundary.interpolate(d)
        boundary_pts[i, 0] = pt.x
        boundary_pts[i, 1] = pt.y

    medial: list[tuple[float, float, float]] = []

    for i in range(n):
        p = boundary_pts[i]
        pos_i = positions[i]

        # Arc-length distances (with wrap-around for closed boundary)
        arc_dists = np.abs(positions - pos_i)
        arc_dists = np.minimum(arc_dists, total_length - arc_dists)

        # Mask: include only points more than exclusion_arc away
        mask = arc_dists > exclusion_arc
        if not mask.any():
            continue

        # Euclidean distances to all boundary points
        diff = boundary_pts - p
        eucl = np.sqrt((diff * diff).sum(axis=1))

        # Find the nearest non-excluded boundary point
        masked_dists = np.where(mask, eucl, np.inf)
        nearest_idx = int(np.argmin(masked_dists))
        min_dist = float(eucl[nearest_idx])

        if min_dist < 1e-9:
            continue

        nearest_pt = boundary_pts[nearest_idx]
        mx = float((p[0] + nearest_pt[0]) * 0.5)
        my = float((p[1] + nearest_pt[1]) * 0.5)
        radius = min_dist * 0.5

        # Only keep midpoints that lie strictly inside the polygon
        if poly.contains(Point(mx, my)):
            medial.append((mx, my, radius))

    return medial


def _split_medial_segments(
    medial_pts: list[tuple[float, float, float]],
    jump_threshold: float,
    min_segment_length: float,
) -> list[list[tuple[float, float, float]]]:
    """Split medial axis points into contiguous segments.

    A new segment starts wherever the distance between consecutive points
    exceeds jump_threshold. Short segments (< min_segment_length path length)
    are discarded.
    """
    if not medial_pts:
        return []

    segments: list[list[tuple[float, float, float]]] = [[medial_pts[0]]]
    for i in range(1, len(medial_pts)):
        x0, y0, _ = medial_pts[i - 1]
        x1, y1, _ = medial_pts[i]
        d = math.hypot(x1 - x0, y1 - y0)
        if d > jump_threshold:
            segments.append([])
        segments[-1].append(medial_pts[i])

    # Filter short segments
    result = []
    for seg in segments:
        if len(seg) < 2:
            continue
        path_len = sum(
            math.hypot(seg[j][0] - seg[j - 1][0], seg[j][1] - seg[j - 1][1])
            for j in range(1, len(seg))
        )
        if path_len >= min_segment_length:
            result.append(seg)
    return result


# ── MEDIAL POINTS → GCODE ─────────────────────────────────────────────────────

def _emit_medial_points(
    gc: GCode,
    segments: list[list[tuple[float, float, float]]],
):
    """Emit G-code for medial axis segments with depth varying by inscribed radius.

    Each segment is a list of (x, y, radius) tuples.
    Between close segments: short retract.  Between far segments: full safe lift.
    """
    t = gc.tool
    safe_traverse_dist = t.safe_z * 2

    for idx, seg in enumerate(segments):
        x0, y0, r0 = seg[0]

        if idx == 0:
            gc.rapid_xy(x0, y0)
        else:
            prev_end = segments[idx - 1][-1]
            dist = math.hypot(x0 - prev_end[0], y0 - prev_end[1])
            if dist < safe_traverse_dist:
                gc.emit(f"G0 Z{t.retract_z:.3f}")
                gc._current_z = t.retract_z
                gc.emit(f"G0 X{x0:.3f} Y{y0:.3f}")
            else:
                gc.safe_lift()
                gc.emit(f"G0 X{x0:.3f} Y{y0:.3f}")

        gc.emit(f"G0 Z{t.retract_z:.3f}")
        gc._current_z = t.retract_z

        prev_z: float | None = None
        for x, y, r in seg:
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

    if segments:
        gc.safe_lift()


# ── CENTERLINE → GCODE (kept for line/rect/circle which still use pygeoops) ──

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
    """V-carve a list of closed contours using medial axis (inscribed circle sweep).

    Uses the F-Engrave-style inscribed circle sweep for smooth curved toolpaths.
    Falls back to pygeoops.centerline() if the sweep produces no points.

    Args:
        densify_distance: Step size along boundary for sweep accuracy (mm).
                          -1 = auto (0.1mm default gives smooth results).
        min_branch_length: Minimum segment path length to emit (mm).
                           -1 = auto (uses 0.5mm default).
    """
    poly = contours_to_polygon(contours)
    if poly is None:
        return

    gc.comment(f"V-carve medial: {label}")

    # Resolve parameters
    step_size = 0.1 if densify_distance <= 0 else densify_distance
    min_seg_len = 0.5 if min_branch_length <= 0 else min_branch_length
    # Jump threshold: points further than this are in different segments
    jump_threshold = max(step_size * 20, 2.0)

    geoms = list(poly.geoms) if isinstance(poly, MultiPolygon) else [poly]
    for geom in geoms:
        if geom.is_empty or geom.area < 1e-6:
            continue

        medial_pts = _inscribed_sweep_single(geom, step_size, exclusion_factor=4.0)

        if medial_pts:
            segments = _split_medial_segments(medial_pts, jump_threshold, min_seg_len)
            if segments:
                _emit_medial_points(gc, segments)
                continue

        # Fallback: pygeoops centerline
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
