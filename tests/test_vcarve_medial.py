"""
Tests for toolpath/vcarve_medial.py.

Verifies:
- contours_to_polygon builds correct shapely polygons (even-odd holes)
- depth_from_radius scales correctly with V-bit angle
- Z varies along centreline (not constant)
- Z never exceeds vbit_depth_max
- No unsafe XY rapids below Z=0
- Works for text glyphs, lines, rects, circles
- min_branch_length prunes short branches
"""

import math
import re
import subprocess
from pathlib import Path as _Path

import pytest

from config import CircleFeature, LineFeature, RectFeature, ToolConfig
from layout import Contour
from toolpath.common import GCode
from toolpath.vcarve_medial import (
    _depth_from_radius,
    contours_to_polygon,
    vcarve_medial_circle,
    vcarve_medial_contours,
    vcarve_medial_line,
    vcarve_medial_rect,
    vcarve_medial_text,
)

# === HELPERS ===

def make_tool(**kwargs) -> ToolConfig:
    defaults = {
        "vbit_angle": 60.0,
        "vbit_depth_max": 2.0,
        "end_mill_dia": 3.0,
        "depth_per_pass": 0.3,
        "safe_z": 5.0,
        "retract_z": 1.0,
        "spindle_rpm": 10000,
        "feeds_xy": 800.0,
        "feeds_z": 200.0,
        "vcarve_densify": 0.2,
        "vcarve_min_branch": 0.1,
    }
    defaults.update(kwargs)
    return ToolConfig(**defaults)


def parse_z_values(gcode: str) -> list[float]:
    """Extract all Z values from G-code moves."""
    vals = []
    for line in gcode.splitlines():
        if line.startswith("(") or not line.strip():
            continue
        m = re.search(r"Z([+-]?\d+\.?\d*)", line)
        if m:
            vals.append(float(m.group(1)))
    return vals


def rapid_xy_below_zero(gcode: str) -> list[str]:
    """Return G0 lines that have XY movement while Z < 0."""
    violations = []
    current_z = 5.0
    prev_xy = (0.0, 0.0)
    for line in gcode.splitlines():
        if line.startswith("G0"):
            zm = re.search(r"Z([+-]?\d+\.?\d*)", line)
            xm = re.search(r"X([+-]?\d+\.?\d*)", line)
            ym = re.search(r"Y([+-]?\d+\.?\d*)", line)
            if zm:
                current_z = float(zm.group(1))
            new_x = float(xm.group(1)) if xm else prev_xy[0]
            new_y = float(ym.group(1)) if ym else prev_xy[1]
            if current_z < -0.001 and (new_x != prev_xy[0] or new_y != prev_xy[1]):
                violations.append(line)
            prev_xy = (new_x, new_y)
    return violations


def rect_contour(x, y, w, h) -> Contour:
    return [
        ("move", [(x, y)]),
        ("line", [(x + w, y)]),
        ("line", [(x + w, y + h)]),
        ("line", [(x, y + h)]),
        ("close", []),
    ]


# === DEPTH FROM RADIUS ===

class TestDepthFromRadius:

    def test_60deg_vbit(self):
        """60° V-bit: depth = radius / tan(30°) = radius * sqrt(3)"""
        tool = make_tool(vbit_angle=60.0, vbit_depth_max=10.0)
        r = 1.0
        expected = r / math.tan(math.radians(30.0))
        assert _depth_from_radius(r, tool) == pytest.approx(expected, rel=1e-4)

    def test_90deg_vbit(self):
        """90° V-bit: depth = radius / tan(45°) = radius"""
        tool = make_tool(vbit_angle=90.0, vbit_depth_max=10.0)
        assert _depth_from_radius(1.0, tool) == pytest.approx(1.0, rel=1e-4)

    def test_clamped_to_max_depth(self):
        tool = make_tool(vbit_angle=60.0, vbit_depth_max=1.0)
        # radius=2mm would give depth=3.46mm, clamped to 1.0
        assert _depth_from_radius(2.0, tool) == pytest.approx(1.0)

    def test_zero_radius_gives_zero_depth(self):
        tool = make_tool(vbit_angle=60.0, vbit_depth_max=2.0)
        assert _depth_from_radius(0.0, tool) == pytest.approx(0.0)

    def test_wider_bit_gives_shallower_cut(self):
        """For same stroke width, wider V-bit angle → shallower depth."""
        narrow = make_tool(vbit_angle=30.0, vbit_depth_max=10.0)
        wide = make_tool(vbit_angle=90.0, vbit_depth_max=10.0)
        assert _depth_from_radius(1.0, narrow) > _depth_from_radius(1.0, wide)


# === CONTOURS TO POLYGON ===

class TestContoursToPolygon:

    def test_simple_rect(self):
        contours = [rect_contour(0, 0, 10, 5)]
        poly = contours_to_polygon(contours)
        assert poly is not None
        assert poly.area == pytest.approx(50.0, rel=0.01)

    def test_two_contours_symmetric_diff(self):
        """Outer rect + inner rect → ring polygon (even-odd)."""
        outer = rect_contour(0, 0, 10, 10)
        inner = rect_contour(2, 2, 6, 6)
        poly = contours_to_polygon([outer, inner])
        assert poly is not None
        # Ring area = 100 - 36 = 64
        assert poly.area == pytest.approx(64.0, rel=0.05)

    def test_degenerate_contour_skipped(self):
        """Contours with < 3 points are skipped."""
        bad = [("move", [(0.0, 0.0)]), ("line", [(1.0, 0.0)])]
        poly = contours_to_polygon([bad])
        assert poly is None

    def test_empty_input(self):
        assert contours_to_polygon([]) is None

    def test_polygon_is_valid(self):
        contours = [rect_contour(0, 0, 20, 10)]
        poly = contours_to_polygon(contours)
        assert poly.is_valid


# === VCARVE MEDIAL CONTOURS ===

class TestVcarveMedialContours:

    def test_produces_gcode(self):
        tool = make_tool()
        gc = GCode(tool)
        contours = [rect_contour(0, 0, 10, 5)]
        vcarve_medial_contours(gc, contours, label="test")
        assert len(gc.lines) > 0
        assert any("G1" in line for line in gc.lines)

    def test_z_never_exceeds_max_depth(self):
        tool = make_tool(vbit_depth_max=1.5)
        gc = GCode(tool)
        contours = [rect_contour(0, 0, 10, 5)]
        vcarve_medial_contours(gc, contours)
        z_vals = parse_z_values(gc.output())
        cutting = [z for z in z_vals if z < 0]
        assert all(z >= -1.5 - 0.001 for z in cutting), f"Z exceeds max depth: {min(cutting)}"

    def test_no_unsafe_rapids(self):
        tool = make_tool()
        gc = GCode(tool)
        contours = [rect_contour(0, 0, 10, 5)]
        vcarve_medial_contours(gc, contours)
        assert rapid_xy_below_zero(gc.output()) == []

    def test_z_varies_not_constant(self):
        """For a non-uniform polygon, Z should vary along the centreline."""
        # L-shape: different widths in different parts
        l_pts = [(0,0),(4,0),(4,3),(2,3),(2,6),(0,6),(0,0)]
        contour: Contour = [("move", [l_pts[0]])] + [("line", [p]) for p in l_pts[1:]] + [("close", [])]
        tool = make_tool(vbit_depth_max=5.0)
        gc = GCode(tool)
        vcarve_medial_contours(gc, [contour])
        z_vals = [z for z in parse_z_values(gc.output()) if z < 0]
        assert len({round(z, 2) for z in z_vals}) > 1, "Z should vary along centreline"

    def test_empty_contours_no_crash(self):
        tool = make_tool()
        gc = GCode(tool)
        vcarve_medial_contours(gc, [])

    def test_min_branch_length_reduces_segments(self):
        """Larger min_branch_length should produce fewer or equal G-code lines."""
        tool_short = make_tool(vcarve_min_branch=0.01)
        tool_long = make_tool(vcarve_min_branch=5.0)
        gc_short = GCode(tool_short)
        gc_long = GCode(tool_long)
        contours = [rect_contour(0, 0, 20, 10)]
        vcarve_medial_contours(gc_short, contours, min_branch_length=0.01)
        vcarve_medial_contours(gc_long, contours, min_branch_length=5.0)
        assert len(gc_long.lines) <= len(gc_short.lines)


# === VCARVE MEDIAL LINE ===

class TestVcarveMedialLine:

    def test_line_produces_gcode(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = LineFeature(x1=0.0, y1=0.0, x2=50.0, y2=0.0)
        vcarve_medial_line(gc, feat)
        assert any("G1" in line or "G0" in line for line in gc.lines)

    def test_line_no_unsafe_rapids(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = LineFeature(x1=0.0, y1=0.0, x2=50.0, y2=25.0)
        vcarve_medial_line(gc, feat)
        assert rapid_xy_below_zero(gc.output()) == []

    def test_line_ends_at_safe_z(self):
        tool = make_tool(safe_z=5.0)
        gc = GCode(tool)
        feat = LineFeature(x1=0.0, y1=0.0, x2=30.0, y2=0.0)
        vcarve_medial_line(gc, feat)
        z_vals = parse_z_values(gc.output())
        assert z_vals[-1] == pytest.approx(5.0)


# === VCARVE MEDIAL RECT ===

class TestVcarveMedialRect:

    def test_rect_produces_gcode(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = RectFeature(x=5.0, y=5.0, width=30.0, height=20.0,
                           strategy="vcarve", depth=1.5)
        vcarve_medial_rect(gc, feat)
        assert any("G1" in line for line in gc.lines)

    def test_rect_no_unsafe_rapids(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = RectFeature(x=5.0, y=5.0, width=30.0, height=20.0,
                           strategy="vcarve", depth=1.5)
        vcarve_medial_rect(gc, feat)
        assert rapid_xy_below_zero(gc.output()) == []

    def test_rect_z_within_max_depth(self):
        tool = make_tool(vbit_depth_max=2.0)
        gc = GCode(tool)
        feat = RectFeature(x=0.0, y=0.0, width=30.0, height=20.0,
                           strategy="vcarve", depth=2.0)
        vcarve_medial_rect(gc, feat)
        z_vals = [z for z in parse_z_values(gc.output()) if z < 0]
        assert all(z >= -2.001 for z in z_vals)


# === VCARVE MEDIAL CIRCLE ===

class TestVcarveMedialCircle:

    def test_circle_produces_gcode(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=20.0,
                              strategy="vcarve", depth=1.5)
        vcarve_medial_circle(gc, feat)
        assert any("G1" in line for line in gc.lines)

    def test_circle_no_unsafe_rapids(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=20.0,
                              strategy="vcarve", depth=1.5)
        vcarve_medial_circle(gc, feat)
        assert rapid_xy_below_zero(gc.output()) == []


# === VCARVE MEDIAL TEXT ===



def _find_roboto() -> str:
    try:
        r = subprocess.run(["fc-match", "--format=%{file}", "Roboto-Bold"],
                           capture_output=True, text=True, timeout=5, check=False)
        p = r.stdout.strip()
        if p and _Path(p).exists():
            return p
    except (OSError, subprocess.SubprocessError):
        pass
    for c in ["/usr/share/fonts/TTF/Roboto-Bold.ttf",
              "/usr/share/fonts/truetype/roboto/Roboto-Bold.ttf"]:
        if _Path(c).exists():
            return c
    return "/usr/share/fonts/TTF/Roboto-Bold.ttf"


_ROBOTO = _find_roboto()


class TestVcarveMedialText:

    FONT = _ROBOTO

    def test_text_produces_gcode(self):
        from config import TextFeature as TF
        from layout import resolve_text
        feat = TF(text="AB", x=50.0, y=25.0, align="center",
                  font=self.FONT, size=10.0)
        layout = resolve_text(feat)
        tool = make_tool()
        gc = GCode(tool)
        vcarve_medial_text(gc, layout, label="AB")
        assert any("G1" in line for line in gc.lines)

    def test_text_z_within_max_depth(self):
        from config import TextFeature as TF
        from layout import resolve_text
        feat = TF(text="H", x=50.0, y=25.0, align="center",
                  font=self.FONT, size=10.0)
        layout = resolve_text(feat)
        tool = make_tool(vbit_depth_max=1.5)
        gc = GCode(tool)
        vcarve_medial_text(gc, layout)
        z_vals = [z for z in parse_z_values(gc.output()) if z < 0]
        assert all(z >= -1.501 for z in z_vals)

    def test_text_no_unsafe_rapids(self):
        from config import TextFeature as TF
        from layout import resolve_text
        feat = TF(text="M", x=50.0, y=25.0, align="center",
                  font=self.FONT, size=10.0)
        layout = resolve_text(feat)
        tool = make_tool()
        gc = GCode(tool)
        vcarve_medial_text(gc, layout)
        assert rapid_xy_below_zero(gc.output()) == []

    def test_text_z_varies(self):
        """V-carve depth should vary — wide strokes deeper than narrow."""
        from config import TextFeature as TF
        from layout import resolve_text
        feat = TF(text="O", x=50.0, y=25.0, align="center",
                  font=self.FONT, size=12.0)
        layout = resolve_text(feat)
        tool = make_tool(vbit_depth_max=5.0)
        gc = GCode(tool)
        vcarve_medial_text(gc, layout)
        z_vals = [z for z in parse_z_values(gc.output()) if z < 0]
        unique = {round(z, 1) for z in z_vals}
        assert len(unique) > 1, "Z should vary for letter O"
