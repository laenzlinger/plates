"""
layout.py — Feature placement and bounding box computation.

Resolves text glyphs to outlines (via fonttools) and computes
bounding boxes for all features. Also handles text alignment
and scaling to the requested cap height.

Coordinate system: X right, Y up, origin bottom-left of plate.
Z=0 = top surface of stock, Z negative = into material.
"""

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from config import (
    CircleFeature,
    Config,
    Feature,
    LineFeature,
    RectFeature,
    TextFeature,
)

# fonttools
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont


# === BOUNDING BOX ===

@dataclass
class BBox:
    xmin: float
    ymin: float
    xmax: float
    ymax: float

    @property
    def width(self):
        return self.xmax - self.xmin

    @property
    def height(self):
        return self.ymax - self.ymin

    @property
    def cx(self):
        return (self.xmin + self.xmax) / 2

    @property
    def cy(self):
        return (self.ymin + self.ymax) / 2


# === GLYPH OUTLINE ===
# A contour is a list of segments. Each segment is one of:
#   ("move",  [(x, y)])
#   ("line",  [(x, y)])
#   ("qcurve", [(cx, cy), (x, y)])       # quadratic bezier
#   ("curve",  [(c1x,c1y),(c2x,c2y),(x,y)]) # cubic bezier
#   ("close", [])

Contour = list[tuple[str, list[tuple[float, float]]]]


@dataclass
class GlyphOutline:
    contours: list[Contour]
    advance_width: float    # in font units


@dataclass
class TextLayout:
    """Resolved text: list of (glyph_outline, x_offset) pairs, scaled to mm."""
    glyphs: list[tuple[GlyphOutline, float]]  # (outline, x_offset_mm)
    bbox: BBox
    scale: float            # font_units → mm


# === FONT CACHE ===

_font_cache: dict[str, TTFont] = {}


def _get_font(font_path: str) -> TTFont:
    if font_path not in _font_cache:
        _font_cache[font_path] = TTFont(font_path)
    return _font_cache[font_path]


def _recording_to_contours(recording: list) -> list[Contour]:
    """Convert RecordingPen recording to our contour format."""
    contours: list[Contour] = []
    current: Contour = []

    for op, args in recording:
        if op == "moveTo":
            if current:
                contours.append(current)
            current = [("move", [args[0]])]   # args[0] is (x, y) tuple
        elif op == "lineTo":
            current.append(("line", [args[0]]))
        elif op == "qCurveTo":
            current.append(("qcurve", list(args)))
        elif op == "curveTo":
            current.append(("curve", list(args)))
        elif op == "endPath" or op == "closePath":
            current.append(("close", []))
            contours.append(current)
            current = []

    if current:
        contours.append(current)

    return contours


def _scale_contours(contours: list[Contour], scale: float, dx: float, dy: float) -> list[Contour]:
    """Scale and translate contours."""
    def transform(pt):
        return (pt[0] * scale + dx, pt[1] * scale + dy)

    result = []
    for contour in contours:
        new_contour: Contour = []
        for seg_type, pts in contour:
            new_contour.append((seg_type, [transform(p) for p in pts]))
        result.append(new_contour)
    return result


def _get_glyph_contours(glyph_set, glyph_name: str) -> list[Contour]:
    """Draw a glyph and return its contours, decomposing composites."""
    from fontTools.pens.recordingPen import RecordingPen

    glyph = glyph_set[glyph_name]
    pen = RecordingPen()
    glyph.draw(pen)

    ops = [op for op, _ in pen.value]
    if "addComponent" in ops:
        # Composite glyph — decompose each component manually
        contours = []
        for op, args in pen.value:
            if op == "addComponent":
                comp_name, transform = args
                comp_contours = _get_glyph_contours(glyph_set, comp_name)
                # Apply component transform (xx, yx, xy, yy, dx, dy)
                xx, yx, xy, yy, dx, dy = transform
                def apply_transform(pt, xx=xx, yx=yx, xy=xy, yy=yy, dx=dx, dy=dy):
                    x, y = pt
                    return (xx * x + xy * y + dx, yx * x + yy * y + dy)
                for contour in comp_contours:
                    new: Contour = []
                    for seg_type, pts in contour:
                        new.append((seg_type, [apply_transform(p) for p in pts]))
                    contours.append(new)
        return contours

    return _recording_to_contours(pen.value)


def resolve_text(feat: TextFeature) -> TextLayout:
    """Extract glyph outlines from TTF and scale to requested cap height."""
    if not feat.font:
        raise ValueError(f"Text feature '{feat.text}' has no font specified")
    font_path = str(Path(feat.font).expanduser())
    font = _get_font(font_path)

    glyph_set = font.getGlyphSet()
    cmap = font.getBestCmap()
    units_per_em = font["head"].unitsPerEm

    # Measure cap height: use 'H' glyph if available, else ascender
    cap_height_units = font["OS/2"].sCapHeight if font["OS/2"].sCapHeight else font["OS/2"].sTypoAscender
    scale = feat.size / cap_height_units  # font_units → mm

    x_cursor = 0.0
    glyphs: list[tuple[GlyphOutline, float]] = []

    for char in feat.text:
        cp = ord(char)
        if cp == 32:  # space
            space_name = cmap.get(cp)
            if space_name and space_name in glyph_set:
                adv = glyph_set[space_name].width
            else:
                adv = units_per_em * 0.25
            x_cursor += adv * scale
            continue

        glyph_name = cmap.get(cp)
        if not glyph_name:
            continue
        glyph = glyph_set[glyph_name]

        contours = _get_glyph_contours(glyph_set, glyph_name)

        outline = GlyphOutline(
            contours=contours,
            advance_width=glyph.width,
        )
        glyphs.append((outline, x_cursor))
        x_cursor += glyph.width * scale

    if not glyphs:
        # Fallback: empty layout at requested position
        return TextLayout(glyphs=[], bbox=BBox(feat.x, feat.y, feat.x, feat.y), scale=scale)

    # Compute raw bounding box (unpositioned)
    all_x = []
    all_y = []
    for outline, x_off in glyphs:
        scaled = _scale_contours(outline.contours, scale, x_off, 0)
        for contour in scaled:
            for _, pts in contour:
                for px, py in pts:
                    all_x.append(px)
                    all_y.append(py)

    raw_bbox = BBox(min(all_x), min(all_y), max(all_x), max(all_y))

    # Alignment offset
    if feat.align == "center":
        ax = feat.x - raw_bbox.width / 2 - raw_bbox.xmin
    elif feat.align == "right":
        ax = feat.x - raw_bbox.xmax
    else:  # left
        ax = feat.x - raw_bbox.xmin

    # Vertical: center on feat.y
    ay = feat.y - raw_bbox.height / 2 - raw_bbox.ymin

    # Apply alignment to glyphs (bake into contours)
    positioned: list[tuple[GlyphOutline, float]] = []
    for outline, x_off in glyphs:
        scaled_contours = _scale_contours(outline.contours, scale, x_off + ax, ay)
        positioned.append((GlyphOutline(contours=scaled_contours, advance_width=outline.advance_width * scale), x_off + ax))

    final_bbox = BBox(
        raw_bbox.xmin + ax,
        raw_bbox.ymin + ay,
        raw_bbox.xmax + ax,
        raw_bbox.ymax + ay,
    )

    return TextLayout(glyphs=positioned, bbox=final_bbox, scale=scale)


# === FEATURE BOUNDING BOXES ===

def feature_bbox(feat: Feature) -> BBox:
    """Return bounding box for a feature (without font resolution)."""
    if isinstance(feat, TextFeature):
        # Approximate: use size as height, estimate width
        w = len(feat.text) * feat.size * 0.6
        h = feat.size
        if feat.align == "center":
            return BBox(feat.x - w / 2, feat.y - h / 2, feat.x + w / 2, feat.y + h / 2)
        elif feat.align == "right":
            return BBox(feat.x - w, feat.y - h / 2, feat.x, feat.y + h / 2)
        else:
            return BBox(feat.x, feat.y - h / 2, feat.x + w, feat.y + h / 2)
    elif isinstance(feat, RectFeature):
        return BBox(feat.x, feat.y, feat.x + feat.width, feat.y + feat.height)
    elif isinstance(feat, CircleFeature):
        r = feat.diameter / 2
        return BBox(feat.x - r, feat.y - r, feat.x + r, feat.y + r)
    elif isinstance(feat, LineFeature):
        return BBox(
            min(feat.x1, feat.x2), min(feat.y1, feat.y2),
            max(feat.x1, feat.x2), max(feat.y1, feat.y2),
        )
    raise ValueError(f"Unknown feature type: {feat}")
