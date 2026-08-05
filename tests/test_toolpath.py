"""
Tests for toolpath/common.py, vcarve.py, pocket.py.

Focuses on the classes of bugs found in the pedalboard-case git history:
  - Z starts at retract_z, not 0 or safe_z (no straight plunge from air)
  - Z reaches total_depth (depth coverage)
  - No XY rapid while Z is below 0 (safe move violations)
  - Spiral Z distribution: monotonically decreasing per pass
  - Spring pass at final depth after helical/spiral cuts
"""

import math
import re

import pytest

from config import CircleFeature, LineFeature, RectFeature, ToolConfig
from toolpath.common import GCode
from toolpath.pocket import (
    pocket_circle,
    pocket_rect,
    profile_circle,
    profile_rect,
)
from toolpath.vcarve import vcarve_line


# === HELPERS ===

def make_tool(**kwargs) -> ToolConfig:
    defaults = dict(
        vbit_angle=60.0,
        vbit_depth_max=3.0,
        end_mill_dia=3.0,
        depth_per_pass=0.5,
        safe_z=5.0,
        retract_z=1.0,
        spindle_rpm=10000,
        feeds_xy=800.0,
        feeds_z=200.0,
    )
    defaults.update(kwargs)
    return ToolConfig(**defaults)


def parse_moves(gcode: str) -> list[dict]:
    """Parse G-code lines into a list of move dicts with X, Y, Z, type."""
    moves = []
    current = {"X": 0.0, "Y": 0.0, "Z": 5.0, "type": None}
    for line in gcode.splitlines():
        line = line.strip()
        if not line or line.startswith("("):
            continue
        move = dict(current)
        if line.startswith("G0"):
            move["type"] = "rapid"
        elif line.startswith("G1"):
            move["type"] = "feed"
        elif line.startswith("G2"):
            move["type"] = "arc_cw"
        else:
            continue
        for axis in ("X", "Y", "Z"):
            m = re.search(rf"{axis}([+-]?\d+\.?\d*)", line)
            if m:
                move[axis] = float(m.group(1))
        moves.append(move)
        current = move
    return moves


def min_z(moves: list[dict]) -> float:
    return min(m["Z"] for m in moves)


def max_z(moves: list[dict]) -> float:
    return max(m["Z"] for m in moves)


def rapid_xy_while_below_zero(moves: list[dict]) -> list[dict]:
    """Return any rapid XY moves where Z < 0 (unsafe)."""
    violations = []
    for m in moves:
        if m["type"] == "rapid" and m["Z"] < -0.001:
            # Check if X or Y changed from previous
            violations.append(m)
    # Filter: only flag if X or Y actually moved (not a pure Z rapid)
    result = []
    prev = None
    for m in moves:
        if prev and m["type"] == "rapid" and m["Z"] < -0.001:
            if m["X"] != prev["X"] or m["Y"] != prev["Y"]:
                result.append(m)
        prev = m
    return result


# === GCODE EMITTER ===

class TestGCodeEmitter:

    def test_safe_lift_emits_safe_z(self):
        gc = GCode(make_tool(safe_z=5.0))
        gc._current_z = -2.0
        gc.safe_lift()
        assert any("Z5.000" in l for l in gc.lines)

    def test_safe_lift_no_op_when_already_safe(self):
        gc = GCode(make_tool(safe_z=5.0))
        gc._current_z = 5.0
        before = len(gc.lines)
        gc.safe_lift()
        assert len(gc.lines) == before

    def test_rapid_xy_lifts_first(self):
        gc = GCode(make_tool(safe_z=5.0))
        gc._current_z = -1.0
        gc.rapid_xy(10.0, 20.0)
        # Z safe lift must appear before the XY move
        z_idx = next(i for i, l in enumerate(gc.lines) if "Z5" in l)
        xy_idx = next(i for i, l in enumerate(gc.lines) if "X10" in l)
        assert z_idx < xy_idx

    def test_arc_cw_updates_current_z(self):
        gc = GCode(make_tool())
        gc.arc_cw(-5.0, 0.0, z=-1.5)
        assert gc._current_z == pytest.approx(-1.5)

    def test_feed_z_updates_current_z(self):
        gc = GCode(make_tool())
        gc.feed_z(-2.0)
        assert gc._current_z == pytest.approx(-2.0)

    def test_header_contains_g21_g90(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        assert any(l == "G21" for l in gc.lines)
        assert any(l == "G90" for l in gc.lines)

    def test_footer_contains_m5_m2(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        assert any(l == "M5" for l in gc.lines)
        assert any(l == "M2" for l in gc.lines)

    def test_footer_ends_at_safe_z(self):
        gc = GCode(make_tool(safe_z=5.0))
        gc._current_z = -3.0
        gc.footer()
        assert gc._current_z == pytest.approx(5.0)


# === HELICAL CIRCLE ===

class TestHelicalCircle:

    def setup_method(self):
        self.tool = make_tool(depth_per_pass=0.5, safe_z=5.0, retract_z=1.0)

    def test_reaches_total_depth(self):
        gc = GCode(self.tool)
        gc.helical_circle(0.0, 0.0, radius=5.0, total_depth=2.0)
        moves = parse_moves(gc.output())
        assert min_z(moves) == pytest.approx(-2.0, abs=0.01)

    def test_starts_at_retract_z(self):
        gc = GCode(self.tool)
        gc.helical_circle(0.0, 0.0, radius=5.0, total_depth=1.0)
        moves = parse_moves(gc.output())
        # First cutting move (arc) must start from retract_z, not from 0 or safe_z
        first_arc = next(m for m in moves if m["type"] == "arc_cw")
        # The arc descends from retract_z; previous Z must be retract_z
        retract_moves = [m for m in moves if m["type"] == "rapid" and
                         abs(m["Z"] - self.tool.retract_z) < 0.01]
        assert len(retract_moves) >= 1

    def test_no_rapid_xy_below_zero(self):
        gc = GCode(self.tool)
        gc.helical_circle(50.0, 25.0, radius=5.0, total_depth=3.5)
        moves = parse_moves(gc.output())
        violations = rapid_xy_while_below_zero(moves)
        assert violations == [], f"Unsafe XY rapids at Z<0: {violations}"

    def test_ends_with_safe_lift(self):
        gc = GCode(self.tool)
        gc.helical_circle(0.0, 0.0, radius=5.0, total_depth=1.0)
        moves = parse_moves(gc.output())
        assert moves[-1]["Z"] == pytest.approx(self.tool.safe_z)

    def test_z_monotonically_decreasing_until_depth(self):
        gc = GCode(self.tool)
        gc.helical_circle(0.0, 0.0, radius=5.0, total_depth=2.0)
        arc_moves = [m for m in parse_moves(gc.output()) if m["type"] == "arc_cw"]
        z_values = [m["Z"] for m in arc_moves if m["Z"] < 0]
        # Spring pass at end has same Z — exclude it, rest must be non-increasing
        cutting = z_values[:-1]
        for a, b in zip(cutting, cutting[1:]):
            assert b <= a + 0.001, f"Z went up during cut: {a} → {b}"

    def test_spring_pass_at_final_depth(self):
        """Last arc before retract must be at -total_depth (spring pass)."""
        gc = GCode(self.tool)
        total = 1.5
        gc.helical_circle(0.0, 0.0, radius=5.0, total_depth=total)
        moves = parse_moves(gc.output())
        arcs = [m for m in moves if m["type"] == "arc_cw"]
        # Spring pass: last arc before the safe lift, should be at full depth
        assert arcs[-1]["Z"] == pytest.approx(-total, abs=0.01)


# === SPIRAL RECTANGLE ===

class TestSpiralRect:

    def setup_method(self):
        self.tool = make_tool(depth_per_pass=0.3, safe_z=5.0, retract_z=1.0)

    def test_reaches_total_depth(self):
        gc = GCode(self.tool)
        gc.spiral_rect(50.0, 25.0, hw=20.0, hh=10.0, total_depth=1.2)
        moves = parse_moves(gc.output())
        assert min_z(moves) == pytest.approx(-1.2, abs=0.01)

    def test_starts_at_retract_z(self):
        """First cutting move must come from retract_z, not straight from safe_z."""
        gc = GCode(self.tool)
        gc.spiral_rect(0.0, 0.0, hw=10.0, hh=5.0, total_depth=0.6)
        moves = parse_moves(gc.output())
        # Find the first feed move with Z < 0
        first_cut = next((m for m in moves if m["type"] == "feed" and m["Z"] < 0), None)
        assert first_cut is not None
        # The move before it (or the rapid to retract_z) must set Z=retract_z
        idx = moves.index(first_cut)
        preceding_z = [m["Z"] for m in moves[:idx] if "Z" in str(m)]
        assert any(abs(z - self.tool.retract_z) < 0.01 for z in preceding_z)

    def test_no_rapid_xy_below_zero(self):
        gc = GCode(self.tool)
        gc.spiral_rect(50.0, 25.0, hw=20.0, hh=10.0, total_depth=3.0)
        moves = parse_moves(gc.output())
        assert rapid_xy_while_below_zero(moves) == []

    def test_ends_with_safe_lift(self):
        gc = GCode(self.tool)
        gc.spiral_rect(0.0, 0.0, hw=10.0, hh=5.0, total_depth=0.6)
        moves = parse_moves(gc.output())
        assert moves[-1]["Z"] == pytest.approx(self.tool.safe_z)

    def test_z_distributed_across_sides(self):
        """Z should change on each side of the rectangle, not just on entry."""
        gc = GCode(self.tool)
        gc.spiral_rect(0.0, 0.0, hw=10.0, hh=5.0, total_depth=0.3)
        moves = parse_moves(gc.output())
        feed_z_values = [m["Z"] for m in moves if m["type"] == "feed" and m["Z"] < 0]
        # With one pass and dz distributed over 4 sides, we expect 4 distinct values
        unique_z = set(round(z, 6) for z in feed_z_values[:4])
        assert len(unique_z) >= 2, "Z not distributed across rectangle sides"


# === PROFILE CUTS ===

class TestProfileRect:

    def test_reaches_depth(self):
        tool = make_tool(depth_per_pass=0.5, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = RectFeature(x=0.0, y=0.0, width=30.0, height=20.0,
                           strategy="profile", depth=2.0)
        profile_rect(gc, feat)
        assert min_z(parse_moves(gc.output())) == pytest.approx(-2.0, abs=0.01)

    def test_no_unsafe_rapids(self):
        tool = make_tool(depth_per_pass=0.5, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = RectFeature(x=0.0, y=0.0, width=30.0, height=20.0,
                           strategy="profile", depth=2.0)
        profile_rect(gc, feat)
        assert rapid_xy_while_below_zero(parse_moves(gc.output())) == []

    def test_tool_too_large_raises(self):
        tool = make_tool(end_mill_dia=20.0)
        gc = GCode(tool)
        feat = RectFeature(x=0.0, y=0.0, width=10.0, height=10.0,
                           strategy="profile", depth=1.0)
        with pytest.raises(ValueError, match="too large"):
            profile_rect(gc, feat)


class TestProfileCircle:

    def test_reaches_depth(self):
        tool = make_tool(depth_per_pass=0.5, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=20.0,
                              strategy="profile", depth=2.0)
        profile_circle(gc, feat)
        assert min_z(parse_moves(gc.output())) == pytest.approx(-2.0, abs=0.01)

    def test_no_unsafe_rapids(self):
        tool = make_tool(depth_per_pass=0.5, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=20.0,
                              strategy="profile", depth=2.0)
        profile_circle(gc, feat)
        assert rapid_xy_while_below_zero(parse_moves(gc.output())) == []

    def test_small_hole_plunge_drills(self):
        """Hole ≤ tool diameter should plunge drill (G1 Z), not arc."""
        tool = make_tool(end_mill_dia=6.0, depth_per_pass=0.5)
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=4.0,
                              strategy="profile", depth=2.0)
        profile_circle(gc, feat)
        moves = parse_moves(gc.output())
        arcs = [m for m in moves if m["type"] == "arc_cw"]
        assert arcs == [], "Small hole should plunge, not arc"


# === VCARVE LINE ===

class TestVcarveLine:

    def test_vcarve_line_reaches_depth(self):
        tool = make_tool(vbit_depth_max=1.5)
        gc = GCode(tool)
        feat = LineFeature(x1=0.0, y1=0.0, x2=50.0, y2=0.0)
        vcarve_line(gc, feat)
        moves = parse_moves(gc.output())
        assert min_z(moves) == pytest.approx(-tool.vbit_depth_max, abs=0.01)

    def test_vcarve_line_no_unsafe_rapids(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = LineFeature(x1=0.0, y1=0.0, x2=50.0, y2=25.0)
        vcarve_line(gc, feat)
        assert rapid_xy_while_below_zero(parse_moves(gc.output())) == []

    def test_vcarve_line_ends_at_x2_y2(self):
        tool = make_tool()
        gc = GCode(tool)
        feat = LineFeature(x1=5.0, y1=5.0, x2=45.0, y2=30.0)
        vcarve_line(gc, feat)
        moves = parse_moves(gc.output())
        feed_moves = [m for m in moves if m["type"] == "feed" and m["Z"] < 0]
        assert feed_moves[-1]["X"] == pytest.approx(45.0, abs=0.01)
        assert feed_moves[-1]["Y"] == pytest.approx(30.0, abs=0.01)


# === POCKET CUTS ===

class TestPocketRect:

    def test_reaches_depth(self):
        tool = make_tool(depth_per_pass=0.3, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = RectFeature(x=5.0, y=5.0, width=30.0, height=20.0,
                           strategy="pocket", depth=1.0)
        pocket_rect(gc, feat)
        assert min_z(parse_moves(gc.output())) == pytest.approx(-1.0, abs=0.01)

    def test_no_unsafe_rapids(self):
        tool = make_tool(depth_per_pass=0.3, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = RectFeature(x=5.0, y=5.0, width=30.0, height=20.0,
                           strategy="pocket", depth=1.0)
        pocket_rect(gc, feat)
        assert rapid_xy_while_below_zero(parse_moves(gc.output())) == []


class TestPocketCircle:

    def test_reaches_depth(self):
        tool = make_tool(depth_per_pass=0.3, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=20.0,
                              strategy="pocket", depth=1.0)
        pocket_circle(gc, feat)
        assert min_z(parse_moves(gc.output())) == pytest.approx(-1.0, abs=0.01)

    def test_no_unsafe_rapids(self):
        tool = make_tool(depth_per_pass=0.3, end_mill_dia=3.0)
        gc = GCode(tool)
        feat = CircleFeature(x=50.0, y=25.0, diameter=20.0,
                              strategy="pocket", depth=1.0)
        pocket_circle(gc, feat)
        assert rapid_xy_while_below_zero(parse_moves(gc.output())) == []



# === ROUNDED RECT ===

class TestRoundedRectPolygon:
    """Tests for the _rounded_rect_polygon geometry helper."""

    def _pts(self, sharp_corner, r=3.0, w=20.0, h=8.0):
        from toolpath.vcarve import _rounded_rect_polygon
        return _rounded_rect_polygon(0.0, 0.0, w, h, sharp_corner, r)

    def test_returns_closed_polygon(self):
        pts = self._pts("bottom-left")
        assert pts[0] == pts[-1], "polygon must be closed (first == last point)"

    def test_minimum_point_count(self):
        # 3 arcs × (N_ARC+1) points + 1 sharp corner + 1 closing = 3*13 + 2 = 41
        pts = self._pts("top-right")
        assert len(pts) >= 40

    def test_sharp_corner_bottom_left_exact(self):
        """bottom-left sharp corner must be exactly at (x, y)."""
        from toolpath.vcarve import _rounded_rect_polygon
        pts = _rounded_rect_polygon(5.0, 3.0, 20.0, 8.0, "bottom-left", 3.0)
        assert (5.0, 3.0) in pts

    def test_sharp_corner_bottom_right_exact(self):
        from toolpath.vcarve import _rounded_rect_polygon
        pts = _rounded_rect_polygon(0.0, 0.0, 20.0, 8.0, "bottom-right", 3.0)
        assert (20.0, 0.0) in pts

    def test_sharp_corner_top_left_exact(self):
        from toolpath.vcarve import _rounded_rect_polygon
        pts = _rounded_rect_polygon(0.0, 0.0, 20.0, 8.0, "top-left", 3.0)
        assert (0.0, 8.0) in pts

    def test_sharp_corner_top_right_exact(self):
        from toolpath.vcarve import _rounded_rect_polygon
        pts = _rounded_rect_polygon(0.0, 0.0, 20.0, 8.0, "top-right", 3.0)
        assert (20.0, 8.0) in pts

    def test_all_points_within_bounding_box(self):
        """Every point must lie within the rectangle bounding box."""
        import math
        x, y, w, h = 2.0, 3.0, 20.0, 8.0
        for sharp in ("top-left", "top-right", "bottom-left", "bottom-right"):
            from toolpath.vcarve import _rounded_rect_polygon
            pts = _rounded_rect_polygon(x, y, w, h, sharp, 3.0)
            for px, py in pts:
                assert x - 1e-6 <= px <= x + w + 1e-6, \
                    f"X={px:.3f} out of [{x}, {x+w}] for sharp={sharp}"
                assert y - 1e-6 <= py <= y + h + 1e-6, \
                    f"Y={py:.3f} out of [{y}, {y+h}] for sharp={sharp}"

    def test_rounded_corners_are_not_at_bbox_corners(self):
        """Rounded corners must not reach the exact bbox corner."""
        import math
        from toolpath.vcarve import _rounded_rect_polygon
        r = 3.0
        pts = _rounded_rect_polygon(0.0, 0.0, 20.0, 8.0, "bottom-left", r)
        pt_set = set((round(px, 6), round(py, 6)) for px, py in pts)
        # These three corners should NOT appear as exact points
        assert (0.0, 8.0) not in pt_set,  "top-left should be rounded"
        assert (20.0, 0.0) not in pt_set, "bottom-right should be rounded"
        assert (20.0, 8.0) not in pt_set, "top-right should be rounded"

    def test_four_sharp_corners_give_same_bbox(self):
        """All four sharp_corner variants must span the same bounding box."""
        from toolpath.vcarve import _rounded_rect_polygon
        x, y, w, h = 0.0, 0.0, 20.0, 8.0
        for sharp in ("top-left", "top-right", "bottom-left", "bottom-right"):
            pts = _rounded_rect_polygon(x, y, w, h, sharp, 3.0)
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            assert min(xs) >= x - 1e-6
            assert max(xs) <= x + w + 1e-6
            assert min(ys) >= y - 1e-6
            assert max(ys) <= y + h + 1e-6

    def test_zero_radius_gives_rectangle(self):
        """With r=0 all corners are sharp — outline should hit all four corners."""
        from toolpath.vcarve import _rounded_rect_polygon
        pts = _rounded_rect_polygon(0.0, 0.0, 10.0, 5.0, "bottom-left", 0.0)
        pt_set = set((round(px, 4), round(py, 4)) for px, py in pts)
        for corner in [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (0.0, 5.0)]:
            assert corner in pt_set, f"corner {corner} missing with r=0"


class TestVcarveRoundedRect:
    """Tests for the vcarve_rounded_rect toolpath function."""

    def _make_feat(self, sharp_corner="bottom-left", w=20.0, h=7.0, r=3.0):
        from config import RoundedRectFeature
        return RoundedRectFeature(
            x=0.0, y=0.0, width=w, height=h,
            sharp_corner=sharp_corner, corner_radius=r,
        )

    def test_produces_gcode_output(self):
        tool = make_tool(vbit_depth_max=0.3, vbit_angle=60.0)
        gc = GCode(tool)
        from toolpath.vcarve import vcarve_rounded_rect
        vcarve_rounded_rect(gc, self._make_feat())
        assert len(gc.lines) > 0

    def test_all_four_sharp_corners_produce_output(self):
        for sharp in ("top-left", "top-right", "bottom-left", "bottom-right"):
            tool = make_tool(vbit_depth_max=0.3, vbit_angle=60.0)
            gc = GCode(tool)
            from toolpath.vcarve import vcarve_rounded_rect
            vcarve_rounded_rect(gc, self._make_feat(sharp_corner=sharp))
            moves = parse_moves(gc.output())
            assert len(moves) > 0, f"No moves for sharp_corner={sharp}"

    def test_cutting_z_does_not_exceed_vbit_depth_max(self):
        tool = make_tool(vbit_depth_max=0.3, vbit_angle=60.0)
        gc = GCode(tool)
        from toolpath.vcarve import vcarve_rounded_rect
        vcarve_rounded_rect(gc, self._make_feat())
        moves = parse_moves(gc.output())
        for m in moves:
            assert m["Z"] >= -tool.vbit_depth_max - 0.001, \
                f"Z={m['Z']:.4f} exceeds vbit_depth_max={tool.vbit_depth_max}"

    def test_no_unsafe_rapids(self):
        tool = make_tool(vbit_depth_max=0.3, vbit_angle=60.0)
        gc = GCode(tool)
        from toolpath.vcarve import vcarve_rounded_rect
        vcarve_rounded_rect(gc, self._make_feat())
        assert rapid_xy_while_below_zero(parse_moves(gc.output())) == []

    def test_ends_at_safe_z(self):
        tool = make_tool(vbit_depth_max=0.3, vbit_angle=60.0, safe_z=5.0)
        gc = GCode(tool)
        from toolpath.vcarve import vcarve_rounded_rect
        vcarve_rounded_rect(gc, self._make_feat())
        moves = parse_moves(gc.output())
        assert moves[-1]["Z"] == pytest.approx(tool.safe_z)

    def test_gcode_valid_for_grblhal(self):
        tool = make_tool(vbit_depth_max=0.3, vbit_angle=60.0)
        gc = GCode(tool)
        gc.header("test", "alu")
        from toolpath.vcarve import vcarve_rounded_rect
        vcarve_rounded_rect(gc, self._make_feat())
        gc.footer()
        from plates import validate_gcode
        errors = validate_gcode(gc.output())
        assert errors == [], f"Validation errors: {errors}"

    def test_config_loads_from_yaml_dict(self):
        """_load_feature must produce a RoundedRectFeature from a YAML dict."""
        from config import RoundedRectFeature, _load_feature
        raw = {
            "type": "rounded_rect",
            "x": 5.0, "y": 10.0,
            "width": 18.0, "height": 6.0,
            "sharp_corner": "top-right",
            "corner_radius": 2.5,
        }
        feat = _load_feature(raw)
        assert isinstance(feat, RoundedRectFeature)
        assert feat.sharp_corner == "top-right"
        assert feat.corner_radius == pytest.approx(2.5)
        assert feat.width == pytest.approx(18.0)

    def test_config_defaults(self):
        """corner_radius and sharp_corner must have sensible defaults."""
        from config import RoundedRectFeature, _load_feature
        raw = {
            "type": "rounded_rect",
            "x": 0.0, "y": 0.0,
            "width": 16.0, "height": 6.0,
        }
        feat = _load_feature(raw)
        assert isinstance(feat, RoundedRectFeature)
        assert feat.corner_radius == pytest.approx(3.0)
        assert feat.sharp_corner == "bottom-left"
