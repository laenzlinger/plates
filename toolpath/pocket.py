"""
toolpath/pocket.py — Pocket and profile cut toolpaths.

profile: cut along the outline of a shape at tool-radius offset,
         through the full stock depth.
pocket:  remove material inside a shape to a given depth.
         Uses contour-parallel offset passes (via shapely).
"""

import math

from shapely.geometry import LinearRing, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from config import CircleFeature, RectFeature, ToolConfig
from layout import TextLayout
from toolpath.common import GCode


# === PROFILE CUTS ===

def profile_rect(gc: GCode, feat: RectFeature, label: str = "rect"):
    """Profile cut around a rectangle (through cut)."""
    t = gc.tool
    cx = feat.x + feat.width / 2
    cy = feat.y + feat.height / 2
    hw = feat.width / 2 - t.tool_radius
    hh = feat.height / 2 - t.tool_radius

    if hw <= 0 or hh <= 0:
        raise ValueError(
            f"Tool diameter {t.end_mill_dia}mm too large for rect "
            f"{feat.width}x{feat.height}mm"
        )

    gc.comment(f"Profile: {label} {feat.width}x{feat.height}mm")
    gc.spiral_rect(cx, cy, hw, hh, feat.depth)


def profile_circle(gc: GCode, feat: CircleFeature, label: str = "circle"):
    """Profile cut around a circle (through cut / hole)."""
    t = gc.tool
    cut_r = feat.diameter / 2 - t.tool_radius

    if cut_r <= 0:
        # Hole ≤ tool diameter: plunge drill
        gc.comment(f"Plunge: {label} dia {feat.diameter}mm")
        gc.rapid_xy(feat.x, feat.y)
        gc.rapid_z(t.retract_z)
        _peck_drill(gc, feat.depth)
        gc.safe_lift()
        return

    gc.comment(f"Profile: {label} dia {feat.diameter}mm")
    gc.helical_circle(feat.x, feat.y, cut_r, feat.depth)


def _peck_drill(gc: GCode, total_depth: float):
    t = gc.tool
    peck = t.depth_per_pass * 2
    current_z = 0.0
    while current_z > -total_depth:
        current_z = max(current_z - peck, -total_depth)
        gc.feed_z(current_z)
        gc.rapid_z(t.retract_z)
    gc.feed_z(-total_depth)


# === POCKET CUTS ===

def pocket_rect(gc: GCode, feat: RectFeature, label: str = "rect pocket"):
    """Pocket a rectangle to a given depth using contour-parallel passes."""
    t = gc.tool
    poly = Polygon([
        (feat.x, feat.y),
        (feat.x + feat.width, feat.y),
        (feat.x + feat.width, feat.y + feat.height),
        (feat.x, feat.y + feat.height),
    ])
    gc.comment(f"Pocket: {label} {feat.width}x{feat.height}mm depth={feat.depth}mm")
    _pocket_polygon(gc, poly, feat.depth)


def pocket_circle(gc: GCode, feat: CircleFeature, label: str = "circle pocket"):
    """Pocket a circle to a given depth."""
    t = gc.tool
    poly = Point(feat.x, feat.y).buffer(feat.diameter / 2, resolution=32)
    gc.comment(f"Pocket: {label} dia {feat.diameter}mm depth={feat.depth}mm")
    _pocket_polygon(gc, poly, feat.depth)


def pocket_text(gc: GCode, layout: TextLayout, depth: float, label: str = "text pocket"):
    """Pocket text outlines to a given depth."""
    from toolpath.vcarve import contour_to_polyline

    gc.comment(f"Pocket: {label} depth={depth}mm")
    for outline, _ in layout.glyphs:
        for contour in outline.contours:
            poly_pts = contour_to_polyline(contour)
            if len(poly_pts) < 3:
                continue
            try:
                from toolpath.vcarve_medial import _make_valid_polygon
                poly = _make_valid_polygon(poly_pts)
                if poly is None:
                    continue
                _pocket_polygon(gc, poly, depth)
            except Exception:
                pass  # skip degenerate contours


def _pocket_polygon(gc: GCode, poly: Polygon, depth: float):
    """Contour-parallel pocket of an arbitrary polygon.

    Offsets the polygon inward by tool_radius steps until the
    polygon degenerates, then cuts each offset contour.
    """
    t = gc.tool
    step = t.end_mill_dia * 0.4   # 40% stepover

    # Build list of offset polygons from outside in
    offsets: list[Polygon | MultiPolygon] = []
    offset_dist = t.tool_radius
    while True:
        shrunk = poly.buffer(-offset_dist)
        if shrunk.is_empty:
            break
        offsets.append(shrunk)
        offset_dist += step

    if not offsets:
        return

    n_passes = math.ceil(depth / t.depth_per_pass)

    for pass_idx in range(n_passes):
        cut_z = -(pass_idx + 1) * t.depth_per_pass
        if cut_z < -depth:
            cut_z = -depth

        # Cut from inside out (better chip clearing)
        for poly_offset in reversed(offsets):
            geoms = (
                list(poly_offset.geoms)
                if isinstance(poly_offset, MultiPolygon)
                else [poly_offset]
            )
            for geom in geoms:
                coords = list(geom.exterior.coords)
                if len(coords) < 2:
                    continue
                gc.rapid_xy(coords[0][0], coords[0][1])
                gc.rapid_z(t.retract_z)
                gc.feed_z(cut_z)
                for x, y in coords[1:]:
                    gc.feed_xy(x, y)
                gc.safe_lift()

    # Spring pass at full depth on outermost offset
    outer = offsets[0]
    geoms = list(outer.geoms) if isinstance(outer, MultiPolygon) else [outer]
    for geom in geoms:
        coords = list(geom.exterior.coords)
        if len(coords) < 2:
            continue
        gc.rapid_xy(coords[0][0], coords[0][1])
        gc.rapid_z(t.retract_z)
        gc.feed_z(-depth)
        for x, y in coords[1:]:
            gc.feed_xy(x, y)
        gc.safe_lift()



def pocket_vcarve_text(
    gc: GCode,
    layout: TextLayout,
    depth: float,
    label: str = "text",
    densify_distance: float = -1,
    min_branch_length: float = -1,
):
    """Pocket + V-carve text in a single file with a tool change.

    Pass 1 (end mill): pocket clears all material inside glyphs to depth.
    M6 T1 tool change: operator swaps to V-bit and sets Z with touch-off macro.
    Pass 2 (V-bit):    medial axis V-carve adds crisp tapered walls.
    """
    from toolpath.vcarve_medial import contours_to_polygon, vcarve_medial_contours

    # === PASS 1: POCKET ===
    gc.comment(f"Pocket pass: {label} depth={depth}mm end mill")
    for outline, _ in layout.glyphs:
        poly = contours_to_polygon(outline.contours)
        if poly is None:
            continue
        geoms = list(poly.geoms) if isinstance(poly, MultiPolygon) else [poly]
        for geom in geoms:
            if geom.is_empty or geom.area < 1e-6:
                continue
            _pocket_polygon(gc, geom, depth)

    # === TOOL CHANGE ===
    gc.safe_lift()
    gc.emit("G53 G0 Z0")           # retract to machine Z home
    gc.emit(f"G53 G0 X{gc.tool.tool_change_x:.0f} Y{gc.tool.tool_change_y:.0f}")
    gc.emit("M5")
    gc.emit("M6 T2")
    gc.emit("M0 (Install V-bit, run Z touch-off macro, then resume)")
    gc.emit(f"M3 S{gc.tool.spindle_rpm}")
    gc.emit("G4 P2")
    gc.emit()

    # === PASS 2: V-CARVE ===
    gc.comment(f"V-carve pass: {label}")
    for outline, _ in layout.glyphs:
        if not outline.contours:
            continue
        vcarve_medial_contours(
            gc, outline.contours,
            label="",
            densify_distance=densify_distance,
            min_branch_length=min_branch_length,
        )
