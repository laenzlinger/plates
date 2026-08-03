"""
toolpath/vcarve.py — V-carve toolpaths from glyph/line outlines.

Strategy: follow the outline of each contour at the Z depth computed
from the local stroke width. For text, this gives a natural V-carved
look where narrow strokes are shallower and wide strokes are deeper.

Simplified approach (no medial axis):
- Flatten bezier curves to polyline segments
- For each segment, plunge to depth = min(half_width / tan(half_angle), max_depth)
- Here we use a fixed depth derived from the requested font size,
  which works well for display text and ornaments.

For a future improvement, a proper straight skeleton / medial axis
(e.g. via the Voronoi approach) would give variable-depth V-carving.
"""

import math
from typing import Iterator

from config import LineFeature, TextFeature, ToolConfig
from layout import Contour, GlyphOutline, TextLayout
from toolpath.common import GCode


# === BEZIER FLATTENING ===

def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _flatten_quadratic(p0, p1, p2, tolerance=0.05) -> list[tuple[float, float]]:
    """Flatten quadratic bezier to polyline."""
    pts = [p0]
    _subdivide_quad(p0, p1, p2, pts, tolerance)
    pts.append(p2)
    return pts


def _subdivide_quad(p0, p1, p2, out, tol):
    mid = _lerp(p0, p2, 0.5)
    ctrl = _lerp(_lerp(p0, p1, 0.5), _lerp(p1, p2, 0.5), 0.5)
    err = math.hypot(ctrl[0] - mid[0], ctrl[1] - mid[1])
    if err < tol:
        out.append(ctrl)
        return
    m01 = _lerp(p0, p1, 0.5)
    m12 = _lerp(p1, p2, 0.5)
    mc  = _lerp(m01, m12, 0.5)
    _subdivide_quad(p0, m01, mc, out, tol)
    out.append(mc)
    _subdivide_quad(mc, m12, p2, out, tol)


def _flatten_cubic(p0, p1, p2, p3, tolerance=0.05) -> list[tuple[float, float]]:
    """Flatten cubic bezier to polyline."""
    pts = [p0]
    _subdivide_cubic(p0, p1, p2, p3, pts, tolerance)
    pts.append(p3)
    return pts


def _subdivide_cubic(p0, p1, p2, p3, out, tol):
    # Check flatness
    d1 = abs((p3[1] - p0[1]) * p1[0] - (p3[0] - p0[0]) * p1[1] + p3[0] * p0[1] - p3[1] * p0[0])
    d2 = abs((p3[1] - p0[1]) * p2[0] - (p3[0] - p0[0]) * p2[1] + p3[0] * p0[1] - p3[1] * p0[0])
    if d1 + d2 < tol:
        out.append(p3)
        return
    m01 = _lerp(p0, p1, 0.5)
    m12 = _lerp(p1, p2, 0.5)
    m23 = _lerp(p2, p3, 0.5)
    m012 = _lerp(m01, m12, 0.5)
    m123 = _lerp(m12, m23, 0.5)
    mc   = _lerp(m012, m123, 0.5)
    _subdivide_cubic(p0, m01, m012, mc, out, tol)
    out.append(mc)
    _subdivide_cubic(mc, m123, m23, p3, out, tol)


def contour_to_polyline(contour: Contour) -> list[tuple[float, float]]:
    """Flatten a contour (with bezier curves) to a polyline."""
    pts: list[tuple[float, float]] = []
    current = (0.0, 0.0)

    for seg_type, seg_pts in contour:
        if seg_type == "move":
            current = seg_pts[0]
            pts.append(current)
        elif seg_type == "line":
            current = seg_pts[0]
            pts.append(current)
        elif seg_type == "qcurve":
            # One or more off-curve points followed by on-curve
            # fonttools qCurveTo: all points are off-curve except last
            on_curve = seg_pts[-1]
            if len(seg_pts) == 2:
                flat = _flatten_quadratic(current, seg_pts[0], seg_pts[1])
                pts.extend(flat[1:])
            else:
                # Decompose implied on-curves
                prev = current
                for i in range(len(seg_pts) - 1):
                    cp = seg_pts[i]
                    if i < len(seg_pts) - 2:
                        next_on = _lerp(cp, seg_pts[i + 1], 0.5)
                    else:
                        next_on = seg_pts[-1]
                    flat = _flatten_quadratic(prev, cp, next_on)
                    pts.extend(flat[1:])
                    prev = next_on
            current = on_curve
        elif seg_type == "curve":
            flat = _flatten_cubic(current, seg_pts[0], seg_pts[1], seg_pts[2])
            pts.extend(flat[1:])
            current = seg_pts[2]
        elif seg_type == "close":
            if pts and pts[0] != pts[-1]:
                pts.append(pts[0])

    return pts


# === V-CARVE DEPTH ===

def _vcarve_depth(half_width_mm: float, tool: ToolConfig) -> float:
    """Compute V-carve depth for a stroke of given half-width.

    depth = half_width / tan(half_angle)
    Clamped to vbit_depth_max.
    """
    tan_half = math.tan(tool.vbit_half_angle)
    depth = half_width_mm / tan_half
    return min(depth, tool.vbit_depth_max)


# === VCARVE GCODE ===

def vcarve_text(gc: GCode, layout: TextLayout, label: str = "text"):
    """Generate V-carve toolpaths for a resolved text layout."""
    t = gc.tool

    gc.comment(f"V-carve: {label}")

    for i, (outline, _) in enumerate(layout.glyphs):
        for contour in outline.contours:
            polyline = contour_to_polyline(contour)
            if len(polyline) < 2:
                continue

            # Estimate stroke half-width from bounding box of this contour
            xs = [p[0] for p in polyline]
            ys = [p[1] for p in polyline]
            stroke_hw = min(max(xs) - min(xs), max(ys) - min(ys)) / 2.0
            stroke_hw = max(stroke_hw, 0.1)  # minimum 0.1mm
            depth = _vcarve_depth(stroke_hw, t)

            # Rapid to start of contour
            gc.rapid_xy(polyline[0][0], polyline[0][1])
            gc.rapid_z(t.retract_z)

            # Plunge to depth
            gc.feed_z(-depth, f=t.feeds_z)

            # Follow contour
            for px, py in polyline[1:]:
                gc.feed_xy(px, py)

            gc.safe_lift()


def vcarve_line(gc: GCode, feat: LineFeature, label: str = "line"):
    """V-carve a single line segment."""
    t = gc.tool
    depth = t.vbit_depth_max  # use max depth for explicit lines

    gc.comment(f"V-carve: {label}")
    gc.rapid_xy(feat.x1, feat.y1)
    gc.rapid_z(t.retract_z)
    gc.feed_z(-depth, f=t.feeds_z)
    gc.feed_xy(feat.x2, feat.y2)
    gc.safe_lift()


def vcarve_contours(gc: GCode, contours: list[Contour], depth: float, label: str = "contour"):
    """V-carve pre-computed contours at a fixed depth."""
    t = gc.tool
    gc.comment(f"V-carve: {label}")

    for contour in contours:
        polyline = contour_to_polyline(contour)
        if len(polyline) < 2:
            continue

        gc.rapid_xy(polyline[0][0], polyline[0][1])
        gc.rapid_z(t.retract_z)
        gc.feed_z(-depth, f=t.feeds_z)
        for px, py in polyline[1:]:
            gc.feed_xy(px, py)
        gc.safe_lift()
