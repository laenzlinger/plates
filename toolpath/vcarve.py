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

from config import LineFeature, RoundedRectFeature, TextFeature, ToolConfig
from layout import Contour, GlyphOutline, TextLayout
from toolpath.common import GCode


# === BEZIER FLATTENING ===

def _lerp(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _flatten_quadratic(p0, p1, p2, tolerance=0.01) -> list[tuple[float, float]]:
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


def _flatten_cubic(p0, p1, p2, p3, tolerance=0.01) -> list[tuple[float, float]]:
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



def _rounded_rect_polygon(
    x: float, y: float,
    width: float, height: float,
    sharp_corner: str,
    corner_radius: float,
) -> list[tuple[float, float]]:
    """Build a rounded-rect outline as a polyline (closed).

    Three corners are rounded with `corner_radius`; the `sharp_corner` is kept
    at exactly 90°. The outline is approximated with quarter-circle arcs of
    `N_ARC` segments each.

    Corners in CNC coordinates (X right, Y up, origin bottom-left of rect):
        bottom-left:  (x,        y)
        bottom-right: (x+width,  y)
        top-right:    (x+width,  y+height)
        top-left:     (x,        y+height)
    """
    import math

    N_ARC = 12   # segments per quarter-circle — smooth enough for V-carving
    r = corner_radius
    x0, y0 = x, y
    x1, y1 = x + width, y + height

    def arc(cx, cy, start_angle_deg, pts):
        """Append a quarter-circle arc (90°) as N_ARC+1 points."""
        for i in range(N_ARC + 1):
            angle = math.radians(start_angle_deg + 90.0 * i / N_ARC)
            pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))

    pts: list[tuple[float, float]] = []

    # Walk CCW from bottom-left: BL → BR → TR → TL → close
    # Each non-sharp corner gets a quarter-circle; sharp corner is a single point.

    # --- Bottom-left corner ---
    if sharp_corner == "bottom-left":
        pts.append((x0, y0))
    else:
        arc(x0 + r, y0 + r, 180, pts)  # centre at (x0+r, y0+r), start 180° (left)

    # Bottom edge → bottom-right corner
    if sharp_corner == "bottom-right":
        pts.append((x1, y0))
    else:
        arc(x1 - r, y0 + r, 270, pts)  # centre at (x1-r, y0+r), start 270° (down)

    # Right edge → top-right corner
    if sharp_corner == "top-right":
        pts.append((x1, y1))
    else:
        arc(x1 - r, y1 - r, 0, pts)    # centre at (x1-r, y1-r), start 0° (right)

    # Top edge → top-left corner
    if sharp_corner == "top-left":
        pts.append((x0, y1))
    else:
        arc(x0 + r, y1 - r, 90, pts)   # centre at (x0+r, y1-r), start 90° (up)

    # Close back to start
    pts.append(pts[0])
    return pts


def vcarve_rounded_rect(gc: GCode, feat: "RoundedRectFeature", label: str = "rounded_rect"):
    """V-carve a rounded rectangle outline using the medial axis.

    Builds a thin-walled polygon (outer outline offset inward by stroke half-width)
    so the medial axis collapses to the centreline of the wall, giving a clean
    V-carved outline at a depth proportional to the wall thickness.

    The wall thickness is chosen to give a cut depth equal to vbit_depth_max
    at the widest point, keeping the engraving visible without cutting too deep
    into powder coat / thin material.
    """
    from shapely.geometry import Polygon
    from toolpath.vcarve_medial import vcarve_medial_contours

    t = gc.tool
    # Wall thickness that produces max depth at the widest stroke point:
    # depth = half_width / tan(half_angle)  =>  half_width = depth * tan(half_angle)
    import math
    stroke_half_width = t.vbit_depth_max * math.tan(t.vbit_half_angle)
    wall = stroke_half_width * 2.0

    outer_pts = _rounded_rect_polygon(
        feat.x, feat.y, feat.width, feat.height,
        feat.sharp_corner, feat.corner_radius,
    )
    outer = Polygon(outer_pts)
    if not outer.is_valid:
        outer = outer.buffer(0)

    inner = outer.buffer(-wall)
    ring_poly = outer.difference(inner) if not inner.is_empty else outer

    if ring_poly.is_empty or ring_poly.area < 1e-6:
        return

    gc.comment(f"V-carve rounded_rect: {label} sharp={feat.sharp_corner}")

    # Convert shapely polygon back to contour format expected by vcarve_medial_contours
    # Use the polygon boundary directly via pygeoops centerline fallback path
    try:
        import pygeoops
        cl = pygeoops.centerline(ring_poly, densify_distance=0.1, min_branch_length=0.3)
    except Exception:
        cl = None

    if cl is None or cl.is_empty:
        return

    from toolpath.vcarve_medial import _emit_centerline
    _emit_centerline(gc, cl, ring_poly.boundary)
