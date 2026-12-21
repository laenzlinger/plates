"""
Tests for layout.py — coordinate transforms, text placement, bounding boxes.

Key bugs caught from git history:
  - axis swap: PCB X (long) → CNC Y, PCB Y (short) → CNC X
  - sign errors in alignment offsets
  - wrong origin in center vs corner mode
"""

import subprocess
from pathlib import Path

import pytest

from config import (
    CircleFeature,
    LineFeature,
    RectFeature,
    TextFeature,
)
from layout import (
    BBox,
    _scale_contours,
    feature_bbox,
    resolve_text,
)
from toolpath.vcarve import contour_to_polyline


def _find_roboto() -> str:
    try:
        r = subprocess.run(
            ["fc-match", "--format=%{file}", "Roboto-Bold"], capture_output=True, text=True, timeout=5, check=False
        )
        p = r.stdout.strip()
        if p and Path(p).exists():
            return p
    except (OSError, subprocess.SubprocessError):
        pass
    for candidate in [
        "/usr/share/fonts/TTF/Roboto-Bold.ttf",
        "/usr/share/fonts/truetype/roboto/Roboto-Bold.ttf",
    ]:
        if Path(candidate).exists():
            return candidate
    return "/usr/share/fonts/TTF/Roboto-Bold.ttf"


FONT = _find_roboto()


# === BOUNDING BOX ===


def test_bbox_dimensions():
    bb = BBox(10, 5, 30, 20)
    assert bb.width == 20
    assert bb.height == 15


def test_bbox_center():
    bb = BBox(0, 0, 10, 20)
    assert bb.cx == 5.0
    assert bb.cy == 10.0


# === FEATURE BBOXES ===


def test_rect_bbox():
    feat = RectFeature(x=5.0, y=10.0, width=20.0, height=8.0)
    bb = feature_bbox(feat)
    assert bb.xmin == 5.0
    assert bb.ymin == 10.0
    assert bb.xmax == 25.0
    assert bb.ymax == 18.0


def test_circle_bbox():
    feat = CircleFeature(x=50.0, y=25.0, diameter=10.0)
    bb = feature_bbox(feat)
    assert bb.xmin == pytest.approx(45.0)
    assert bb.xmax == pytest.approx(55.0)
    assert bb.ymin == pytest.approx(20.0)
    assert bb.ymax == pytest.approx(30.0)


def test_line_bbox_horizontal():
    feat = LineFeature(x1=5.0, y1=10.0, x2=40.0, y2=10.0)
    bb = feature_bbox(feat)
    assert bb.xmin == 5.0
    assert bb.xmax == 40.0
    assert bb.ymin == bb.ymax == 10.0


def test_line_bbox_diagonal():
    feat = LineFeature(x1=0.0, y1=0.0, x2=30.0, y2=20.0)
    bb = feature_bbox(feat)
    assert bb.xmax == 30.0
    assert bb.ymax == 20.0


def test_text_bbox_center_align():
    feat = TextFeature(text="AB", x=50.0, y=25.0, size=10.0, align="center")
    bb = feature_bbox(feat)
    # Center of bbox should be at (50, 25)
    assert bb.cx == pytest.approx(50.0)
    assert bb.cy == pytest.approx(25.0)


def test_text_bbox_left_align():
    feat = TextFeature(text="X", x=10.0, y=15.0, size=8.0, align="left")
    bb = feature_bbox(feat)
    assert bb.xmin == pytest.approx(10.0)


def test_text_bbox_right_align():
    feat = TextFeature(text="X", x=70.0, y=15.0, size=8.0, align="right")
    bb = feature_bbox(feat)
    assert bb.xmax == pytest.approx(70.0)


# === SCALE CONTOURS ===


def test_scale_contours_identity():
    contour = [("move", [(1.0, 2.0)]), ("line", [(3.0, 4.0)])]
    result = _scale_contours([contour], scale=1.0, dx=0.0, dy=0.0)
    assert result[0][0][1][0] == pytest.approx((1.0, 2.0))
    assert result[0][1][1][0] == pytest.approx((3.0, 4.0))


def test_scale_contours_scale():
    contour = [("move", [(1.0, 2.0)]), ("line", [(4.0, 6.0)])]
    result = _scale_contours([contour], scale=2.0, dx=0.0, dy=0.0)
    assert result[0][0][1][0] == pytest.approx((2.0, 4.0))
    assert result[0][1][1][0] == pytest.approx((8.0, 12.0))


def test_scale_contours_translate():
    contour = [("move", [(0.0, 0.0)]), ("line", [(1.0, 1.0)])]
    result = _scale_contours([contour], scale=1.0, dx=5.0, dy=10.0)
    assert result[0][0][1][0] == pytest.approx((5.0, 10.0))
    assert result[0][1][1][0] == pytest.approx((6.0, 11.0))


def test_scale_contours_scale_and_translate():
    contour = [("move", [(1.0, 1.0)])]
    result = _scale_contours([contour], scale=3.0, dx=1.0, dy=2.0)
    assert result[0][0][1][0] == pytest.approx((4.0, 5.0))


# === CONTOUR TO POLYLINE ===


def test_contour_polyline_lines_only():
    contour = [
        ("move", [(0.0, 0.0)]),
        ("line", [(5.0, 0.0)]),
        ("line", [(5.0, 5.0)]),
        ("close", []),
    ]
    pts = contour_to_polyline(contour)
    assert pts[0] == pytest.approx((0.0, 0.0))
    assert pts[1] == pytest.approx((5.0, 0.0))
    assert pts[2] == pytest.approx((5.0, 5.0))
    # close adds first point at end
    assert pts[-1] == pytest.approx((0.0, 0.0))


def test_contour_polyline_closed_shape_ends_at_start():
    contour = [
        ("move", [(0.0, 0.0)]),
        ("line", [(10.0, 0.0)]),
        ("line", [(10.0, 10.0)]),
        ("line", [(0.0, 10.0)]),
        ("close", []),
    ]
    pts = contour_to_polyline(contour)
    assert pts[0] == pts[-1]


def test_contour_polyline_quadratic_bezier_produces_points():
    # Simple quadratic: start → control → end
    contour = [
        ("move", [(0.0, 0.0)]),
        ("qcurve", [(5.0, 10.0), (10.0, 0.0)]),
        ("close", []),
    ]
    pts = contour_to_polyline(contour)
    # Should have more than just start and end
    assert len(pts) > 3
    # All points should be between x=0 and x=10
    for x, y in pts:
        assert -0.01 <= x <= 10.01


def test_contour_polyline_cubic_bezier_produces_points():
    contour = [
        ("move", [(0.0, 0.0)]),
        ("curve", [(3.0, 10.0), (7.0, 10.0), (10.0, 0.0)]),
        ("close", []),
    ]
    pts = contour_to_polyline(contour)
    assert len(pts) > 3


# === TEXT LAYOUT ===


def test_resolve_text_produces_glyphs():
    feat = TextFeature(
        text="AB",
        x=50.0,
        y=25.0,
        align="center",
        font=FONT,
        size=8.0,
        strategy="vcarve",
    )
    layout = resolve_text(feat)
    assert len(layout.glyphs) == 2


def test_resolve_text_bbox_height_matches_size():
    feat = TextFeature(
        text="H",
        x=50.0,
        y=25.0,
        align="center",
        font=FONT,
        size=8.0,
        strategy="vcarve",
    )
    layout = resolve_text(feat)
    # Cap height should be close to requested size (within 20%)
    assert layout.bbox.height == pytest.approx(8.0, rel=0.2)


def test_resolve_text_center_align_x():
    """Center-aligned text bbox should be centered on feat.x."""
    feat = TextFeature(
        text="PLATES",
        x=40.0,
        y=15.0,
        align="center",
        font=FONT,
        size=8.0,
        strategy="vcarve",
    )
    layout = resolve_text(feat)
    assert layout.bbox.cx == pytest.approx(40.0, abs=1.0)


def test_resolve_text_center_align_y():
    """Center-aligned text bbox should be centered on feat.y."""
    feat = TextFeature(
        text="PLATES",
        x=40.0,
        y=15.0,
        align="center",
        font=FONT,
        size=8.0,
        strategy="vcarve",
    )
    layout = resolve_text(feat)
    assert layout.bbox.cy == pytest.approx(15.0, abs=1.0)


def test_resolve_text_left_align_starts_at_x():
    feat = TextFeature(
        text="AB",
        x=10.0,
        y=15.0,
        align="left",
        font=FONT,
        size=8.0,
        strategy="vcarve",
    )
    layout = resolve_text(feat)
    assert layout.bbox.xmin == pytest.approx(10.0, abs=0.5)


def test_resolve_text_right_align_ends_at_x():
    feat = TextFeature(
        text="AB",
        x=70.0,
        y=15.0,
        align="right",
        font=FONT,
        size=8.0,
        strategy="vcarve",
    )
    layout = resolve_text(feat)
    assert layout.bbox.xmax == pytest.approx(70.0, abs=0.5)


def test_resolve_text_larger_size_larger_bbox():
    def bbox_height(size):
        feat = TextFeature(
            text="H",
            x=50.0,
            y=25.0,
            align="center",
            font=FONT,
            size=size,
        )
        return resolve_text(feat).bbox.height

    assert bbox_height(12.0) > bbox_height(8.0)


def test_resolve_text_no_font_raises():
    feat = TextFeature(text="X", x=10.0, y=10.0, font="", size=8.0)
    with pytest.raises(ValueError, match="no font"):
        resolve_text(feat)


def test_resolve_text_space_handled():
    """Space character should not crash and should produce no glyph outline."""
    feat = TextFeature(
        text="A B",
        x=50.0,
        y=25.0,
        align="center",
        font=FONT,
        size=8.0,
    )
    layout = resolve_text(feat)
    # "A B" → 2 glyphs (A and B), space has no contours
    assert len(layout.glyphs) == 2


def test_resolve_text_contours_are_tuples_of_coords():
    """Each segment point must be a (x, y) tuple, not a bare int."""
    feat = TextFeature(
        text="P",
        x=50.0,
        y=25.0,
        align="center",
        font=FONT,
        size=8.0,
    )
    layout = resolve_text(feat)
    for outline, _ in layout.glyphs:
        for contour in outline.contours:
            for seg_type, pts in contour:
                for pt in pts:
                    assert len(pt) == 2, f"Expected (x,y) tuple, got {pt!r}"
                    assert isinstance(pt[0], (int, float))
                    assert isinstance(pt[1], (int, float))
