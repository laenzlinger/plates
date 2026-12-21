"""
preview.py — SVG preview of a plate with all features.

Renders the plate outline, border, and each feature's approximate
footprint. Text is rendered as filled outlines (actual glyph shapes).
Viewbox matches plate dimensions in mm (1 SVG unit = 1 mm).

Output is a standalone SVG suitable for browser preview or
conversion to PDF with rsvg-convert.
"""

from pathlib import Path

import svgwrite

from config import (
    CircleFeature,
    Config,
    FrameFeature,
    LineFeature,
    RectFeature,
    RoundedRectFeature,
    TextFeature,
)
from layout import TextLayout, resolve_text
from toolpath.vcarve import contour_to_polyline

# === COLORS ===
COLOR_PLATE = "#d4c5a9"  # wood / light metal tone
COLOR_PLATE_ALU = "#c8c8c8"
COLOR_BORDER = "#8b7355"
COLOR_FEATURE = "#3a2a1a"  # dark cut
COLOR_STROKE = "#1a1a1a"


def _plate_color(material: str) -> str:
    return COLOR_PLATE_ALU if material == "alu" else COLOR_PLATE


def _contour_to_svg_path(contour, flip_y: float) -> str:
    """Convert a layout contour to an SVG path d string.

    flip_y: plate height — used to flip Y axis (SVG Y down, CNC Y up).
    """
    pts = contour_to_polyline(contour)
    if len(pts) < 2:
        return ""
    d = [f"M {pts[0][0]:.3f} {flip_y - pts[0][1]:.3f}"]
    for px, py in pts[1:]:
        d.append(f"L {px:.3f} {flip_y - py:.3f}")
    d.append("Z")
    return " ".join(d)


def generate(config: Config, layouts: dict, output_path: str | Path):
    """Render SVG preview.

    Args:
        config: loaded Config
        layouts: dict mapping feature index → TextLayout (for text features)
        output_path: path to write .svg file
    """
    p = config.plate
    w = p.width
    h = p.height

    # SVG viewBox in mm
    dwg = svgwrite.Drawing(
        str(output_path),
        size=(f"{w}mm", f"{h}mm"),
        viewBox=f"0 0 {w} {h}",
    )

    # Background
    dwg.add(
        dwg.rect(
            insert=(0, 0),
            size=(w, h),
            fill=_plate_color(p.material),
            stroke=COLOR_STROKE,
            stroke_width=0.3,
        )
    )

    # Border line (if set)
    if p.border > 0:
        b = p.border
        dwg.add(
            dwg.rect(
                insert=(b, b),
                size=(w - 2 * b, h - 2 * b),
                fill="none",
                stroke=COLOR_BORDER,
                stroke_width=0.3,
            )
        )

    # Features
    for i, feat in enumerate(config.features):
        if isinstance(feat, TextFeature):
            layout = layouts.get(i)
            if layout:
                _draw_text(dwg, layout, h)
            else:
                # Fallback: draw bounding box approximation
                from layout import feature_bbox

                bb = feature_bbox(feat)
                dwg.add(
                    dwg.rect(
                        insert=(bb.xmin, h - bb.ymax),
                        size=(bb.width, bb.height),
                        fill=COLOR_FEATURE,
                        opacity=0.7,
                    )
                )

        elif isinstance(feat, RectFeature):
            dwg.add(
                dwg.rect(
                    insert=(feat.x, h - feat.y - feat.height),
                    size=(feat.width, feat.height),
                    fill="none" if feat.strategy == "profile" else COLOR_FEATURE,
                    stroke=COLOR_FEATURE,
                    stroke_width=0.4,
                )
            )

        elif isinstance(feat, CircleFeature):
            dwg.add(
                dwg.circle(
                    center=(feat.x, h - feat.y),
                    r=feat.diameter / 2,
                    fill="none" if feat.strategy == "profile" else COLOR_FEATURE,
                    stroke=COLOR_FEATURE,
                    stroke_width=0.4,
                )
            )

        elif isinstance(feat, LineFeature):
            dwg.add(
                dwg.line(
                    start=(feat.x1, h - feat.y1),
                    end=(feat.x2, h - feat.y2),
                    stroke=COLOR_FEATURE,
                    stroke_width=0.5,
                )
            )

        elif isinstance(feat, RoundedRectFeature):
            from toolpath.vcarve import _rounded_rect_polygon

            pts = _rounded_rect_polygon(
                feat.x,
                feat.y,
                feat.width,
                feat.height,
                feat.sharp_corner,
                feat.corner_radius,
            )
            # Build SVG path (flip Y)
            d = [f"M {pts[0][0]:.3f} {h - pts[0][1]:.3f}"]
            for px, py in pts[1:]:
                d.append(f"L {px:.3f} {h - py:.3f}")
            d.append("Z")
            dwg.add(
                dwg.path(
                    d=" ".join(d),
                    fill="none",
                    stroke=COLOR_FEATURE,
                    stroke_width=0.4,
                )
            )

        elif isinstance(feat, FrameFeature):
            from ornament.frame import FrameConfig, build_frame
            from toolpath.vcarve import contour_to_polyline

            try:
                fc = FrameConfig(
                    corner=feat.corner,
                    edge=feat.edge,
                    collection=feat.collection,
                    edge_collection=feat.edge_collection,
                    margin=feat.margin,
                    corner_size=feat.corner_size,
                    edge_thickness=feat.edge_thickness,
                    tile=feat.tile,
                    tile_h=feat.tile_h,
                    tile_v=feat.tile_v,
                    corner_raw=feat.corner_raw,
                    edge_flip_y=feat.edge_flip_y,
                    edge_scale=feat.edge_scale,
                )
                frame_contours = build_frame(p.width, p.height, fc)
                paths = []
                for contour in frame_contours:
                    pts = contour_to_polyline(contour)
                    if len(pts) < 2:
                        continue
                    d = [f"M {pts[0][0]:.3f} {h - pts[0][1]:.3f}"]
                    for px, py in pts[1:]:
                        d.append(f"L {px:.3f} {h - py:.3f}")
                    paths.append(" ".join(d))
                if paths:
                    dwg.add(
                        dwg.path(
                            d=" ".join(paths),
                            fill=COLOR_FEATURE,
                            fill_rule="evenodd",
                            stroke="none",
                        )
                    )
            except Exception as e:
                print(f"  WARNING: frame preview failed: {e}")

    dwg.save()


def _draw_text(dwg, layout: TextLayout, flip_y: float):
    """Draw resolved glyph outlines as filled SVG paths."""
    paths = []
    for outline, _ in layout.glyphs:
        for contour in outline.contours:
            d = _contour_to_svg_path(contour, flip_y)
            if d:
                paths.append(d)

    if not paths:
        return

    # Combine all contours into one path element with even-odd fill
    combined = " ".join(paths)
    dwg.add(
        dwg.path(
            d=combined,
            fill=COLOR_FEATURE,
            fill_rule="nonzero",
            stroke="none",
        )
    )


def resolve_layouts(config: Config) -> dict:
    """Resolve text layouts for all text features. Returns {index: TextLayout}."""
    layouts = {}
    for i, feat in enumerate(config.features):
        if isinstance(feat, TextFeature):
            try:
                layouts[i] = resolve_text(feat)
            except Exception as e:
                print(f"  WARNING: could not resolve text feature[{i}] '{feat.text}': {e}")
    return layouts
