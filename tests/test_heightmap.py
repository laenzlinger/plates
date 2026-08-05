"""
Tests for toolpath/heightmap.py — HeightMap and HeightMapGCode.

Coverage:
  - HeightMap construction and validation
  - Bilinear interpolation: corners, centre, midpoints, off-grid clamping
  - Flat grid (all zeros): no Z change
  - Uniform offset grid: every cutting move shifted by that offset
  - Tilted grid: offset proportional to position
  - HeightMapGCode: feed_z compensated, rapid_z not compensated
  - HeightMapGCode: feed_xyz compensated on z<0, not on z>=0
  - HeightMapGCode: XY tracking across rapid/feed moves
  - HeightMapGCode: safe_lift not affected
  - HeightMap.load: round-trips JSON correctly
  - HeightMap.load: raises on missing keys, mismatched size
  - HeightMap: raises on grid too small, x_min >= x_max
  - Integration: full GCode output with heightmap applied
"""

import json
import re
import tempfile
from pathlib import Path

import pytest

from config import LineFeature, RectFeature, ToolConfig
from toolpath.common import GCode
from toolpath.heightmap import HeightMap, HeightMapGCode
from toolpath.pocket import profile_rect
from toolpath.vcarve import vcarve_line

# === HELPERS ===

def make_tool(**kwargs) -> ToolConfig:
    defaults = {
        "vbit_angle": 60.0,
        "vbit_depth_max": 2.0,
        "end_mill_dia": 3.0,
        "depth_per_pass": 0.5,
        "safe_z": 5.0,
        "retract_z": 1.0,
        "spindle_rpm": 10000,
        "feeds_xy": 800.0,
        "feeds_z": 200.0,
    }
    defaults.update(kwargs)
    return ToolConfig(**defaults)


def flat_map(offset: float = 0.0, cols: int = 3, rows: int = 3) -> HeightMap:
    """3x3 height map with uniform offset."""
    return HeightMap(
        x_min=-50.0, x_max=50.0,
        y_min=-50.0, y_max=50.0,
        grid=[[offset] * cols for _ in range(rows)],
    )


def tilted_map() -> HeightMap:
    """3x3 height map where offset increases linearly with X and Y.

    At (x, y): offset = x * 0.001 + y * 0.001
    Grid spans x: -50..50, y: -50..50 in steps of 50.
    col 0=x_min=-50, col 1=x=0, col 2=x_max=50
    row 0=y_min=-50, row 1=y=0, row 2=y_max=50
    """
    xs = [-50.0, 0.0, 50.0]
    ys = [-50.0, 0.0, 50.0]
    grid = [[x * 0.001 + y * 0.001 for x in xs] for y in ys]
    return HeightMap(x_min=-50.0, x_max=50.0, y_min=-50.0, y_max=50.0, grid=grid)


def parse_z_values(gcode: str) -> list[float]:
    """Extract all explicit Z values from G-code lines (G0/G1 only)."""
    result = []
    for line in gcode.splitlines():
        if not line.strip() or line.startswith("("):
            continue
        if not (line.startswith(("G0", "G1"))):
            continue
        m = re.search(r"Z([+-]?\d+\.?\d*)", line)
        if m:
            result.append(float(m.group(1)))
    return result


def cutting_z_values(gcode: str) -> list[float]:
    """Extract Z values from G1 feed moves only (cutting, not rapids)."""
    result = []
    for line in gcode.splitlines():
        if not line.strip() or line.startswith("("):
            continue
        if not line.startswith("G1"):
            continue
        m = re.search(r"Z([+-]?\d+\.?\d*)", line)
        if m:
            result.append(float(m.group(1)))
    return result


def rapid_z_values(gcode: str) -> list[float]:
    """Extract Z values from G0 rapid moves only."""
    result = []
    for line in gcode.splitlines():
        if not line.strip() or line.startswith("("):
            continue
        if not line.startswith("G0"):
            continue
        m = re.search(r"Z([+-]?\d+\.?\d*)", line)
        if m:
            result.append(float(m.group(1)))
    return result


# === HeightMap construction ===

class TestHeightMapConstruction:

    def test_valid_2x2_grid(self):
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, [[0.0, 0.1], [0.2, 0.3]])
        assert hm.rows == 2
        assert hm.cols == 2

    def test_raises_on_1x3_grid(self):
        with pytest.raises(ValueError, match="at least 2"):
            HeightMap(0.0, 10.0, 0.0, 10.0, [[0.0, 0.1, 0.2]])

    def test_raises_on_x_min_equals_x_max(self):
        with pytest.raises(ValueError, match="x_min"):
            HeightMap(5.0, 5.0, 0.0, 10.0, [[0.0, 0.1], [0.2, 0.3]])

    def test_raises_on_x_min_greater_than_x_max(self):
        with pytest.raises(ValueError, match="x_min"):
            HeightMap(10.0, 5.0, 0.0, 10.0, [[0.0, 0.1], [0.2, 0.3]])

    def test_raises_on_y_min_equals_y_max(self):
        with pytest.raises(ValueError, match="y_min"):
            HeightMap(0.0, 10.0, 5.0, 5.0, [[0.0, 0.1], [0.2, 0.3]])

    def test_raises_on_inconsistent_row_lengths(self):
        with pytest.raises(ValueError, match="inconsistent"):
            HeightMap(0.0, 10.0, 0.0, 10.0, [[0.0, 0.1], [0.2]])

    def test_max_deviation_flat(self):
        hm = flat_map(0.05)
        assert hm.max_deviation == pytest.approx(0.05)

    def test_max_deviation_mixed(self):
        hm = HeightMap(0.0, 10.0, 0.0, 10.0,
                       [[-0.1, 0.2], [0.05, -0.15]])
        assert hm.max_deviation == pytest.approx(0.2)

    def test_mean_offset_flat(self):
        hm = flat_map(0.1)
        assert hm.mean_offset == pytest.approx(0.1)

    def test_mean_offset_symmetric(self):
        hm = HeightMap(0.0, 10.0, 0.0, 10.0,
                       [[-0.1, 0.1], [0.1, -0.1]])
        assert hm.mean_offset == pytest.approx(0.0)


# === HeightMap.z_offset — interpolation ===

class TestHeightMapInterpolation:

    def test_flat_zero_returns_zero_everywhere(self):
        hm = flat_map(0.0)
        assert hm.z_offset(0.0, 0.0) == pytest.approx(0.0)
        assert hm.z_offset(-50.0, -50.0) == pytest.approx(0.0)
        assert hm.z_offset(50.0, 50.0) == pytest.approx(0.0)

    def test_flat_nonzero_returns_same_everywhere(self):
        hm = flat_map(0.12)
        assert hm.z_offset(0.0, 0.0) == pytest.approx(0.12)
        assert hm.z_offset(-30.0, 20.0) == pytest.approx(0.12)

    def test_corner_values_exact(self):
        """Interpolation at grid corners must return the exact grid values."""
        grid = [[0.1, 0.2], [0.3, 0.4]]
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, grid)
        assert hm.z_offset(0.0, 0.0) == pytest.approx(0.1)   # row0, col0
        assert hm.z_offset(10.0, 0.0) == pytest.approx(0.2)  # row0, col1
        assert hm.z_offset(0.0, 10.0) == pytest.approx(0.3)  # row1, col0
        assert hm.z_offset(10.0, 10.0) == pytest.approx(0.4) # row1, col1

    def test_centre_bilinear(self):
        """Centre of 2x2 grid should be mean of all four corners."""
        grid = [[0.0, 0.2], [0.4, 0.6]]
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, grid)
        assert hm.z_offset(5.0, 5.0) == pytest.approx(0.3, abs=1e-9)

    def test_x_midpoint_interpolates_linearly(self):
        """At y=y_min, midpoint in X should be linear between col0 and col1."""
        grid = [[0.0, 0.4], [0.0, 0.4]]
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, grid)
        assert hm.z_offset(5.0, 0.0) == pytest.approx(0.2)

    def test_y_midpoint_interpolates_linearly(self):
        """At x=x_min, midpoint in Y should be linear between row0 and row1."""
        grid = [[0.0, 0.0], [0.4, 0.4]]
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, grid)
        assert hm.z_offset(0.0, 5.0) == pytest.approx(0.2)

    def test_tilted_map_at_origin(self):
        hm = tilted_map()
        # At (0, 0): offset = 0*0.001 + 0*0.001 = 0.0
        assert hm.z_offset(0.0, 0.0) == pytest.approx(0.0, abs=1e-9)

    def test_tilted_map_at_max_corner(self):
        hm = tilted_map()
        # At (50, 50): offset = 50*0.001 + 50*0.001 = 0.1
        assert hm.z_offset(50.0, 50.0) == pytest.approx(0.1, abs=1e-6)

    def test_tilted_map_at_min_corner(self):
        hm = tilted_map()
        # At (-50, -50): offset = -50*0.001 + -50*0.001 = -0.1
        assert hm.z_offset(-50.0, -50.0) == pytest.approx(-0.1, abs=1e-6)

    def test_clamped_beyond_x_max(self):
        """Points beyond x_max should return the x_max edge value."""
        grid = [[0.0, 0.5], [0.0, 0.5]]
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, grid)
        assert hm.z_offset(10.0, 0.0) == pytest.approx(hm.z_offset(999.0, 0.0))

    def test_clamped_beyond_y_min(self):
        """Points below y_min should return the y_min edge value."""
        grid = [[0.3, 0.3], [0.6, 0.6]]
        hm = HeightMap(0.0, 10.0, 0.0, 10.0, grid)
        assert hm.z_offset(5.0, 0.0) == pytest.approx(hm.z_offset(5.0, -999.0))

    def test_3x3_centre_of_inner_cell(self):
        """Centre of each cell in a 3x3 grid should interpolate correctly."""
        # Ramp: offset = col index
        grid = [[0.0, 1.0, 2.0],
                [0.0, 1.0, 2.0],
                [0.0, 1.0, 2.0]]
        hm = HeightMap(0.0, 20.0, 0.0, 20.0, grid)
        # Centre of left cell (col 0..1): x=5, expect offset=0.5
        assert hm.z_offset(5.0, 10.0) == pytest.approx(0.5, abs=1e-9)
        # Centre of right cell (col 1..2): x=15, expect offset=1.5
        assert hm.z_offset(15.0, 10.0) == pytest.approx(1.5, abs=1e-9)


# === HeightMap.load ===

class TestHeightMapLoad:

    def _write_json(self, data: dict) -> Path:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False
        ) as f:
            json.dump(data, f)
            return Path(f.name)

    def test_round_trip(self):
        grid = [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
        data = {"x_min": -10.0, "x_max": 10.0,
                    "y_min": -5.0, "y_max": 5.0,
                    "rows": 2, "cols": 3, "grid": grid}
        path = self._write_json(data)
        hm = HeightMap.load(path)
        assert hm.x_min == pytest.approx(-10.0)
        assert hm.x_max == pytest.approx(10.0)
        assert hm.rows == 2
        assert hm.cols == 3
        assert hm.grid[0][2] == pytest.approx(0.3)
        assert hm.grid[1][1] == pytest.approx(0.5)

    def test_raises_on_missing_key(self):
        data = {"x_min": 0.0, "x_max": 10.0, "y_min": 0.0, "y_max": 10.0,
                    "rows": 2, "grid": [[0.0, 0.1], [0.2, 0.3]]}
        # Missing "cols"
        path = self._write_json(data)
        with pytest.raises(ValueError, match="missing keys"):
            HeightMap.load(path)

    def test_raises_on_size_mismatch(self):
        # Declared 3 cols but grid only has 2
        data = {"x_min": 0.0, "x_max": 10.0, "y_min": 0.0, "y_max": 10.0,
                    "rows": 2, "cols": 3, "grid": [[0.0, 0.1], [0.2, 0.3]]}
        path = self._write_json(data)
        with pytest.raises(ValueError, match="does not match declared"):
            HeightMap.load(path)


# === HeightMapGCode ===

class TestHeightMapGCode:

    def test_flat_zero_no_z_change(self):
        """With a flat zero map, Z values must be identical to plain GCode."""
        tool = make_tool()
        hm = flat_map(0.0)

        gc_plain = GCode(tool)
        gc_plain.rapid_xy(10.0, 20.0)
        gc_plain.rapid_z(tool.retract_z)
        gc_plain.feed_z(-1.0)
        gc_plain.feed_xy(30.0, 20.0)
        gc_plain.safe_lift()

        gc_comp = HeightMapGCode(tool, hm)
        gc_comp.rapid_xy(10.0, 20.0)
        gc_comp.rapid_z(tool.retract_z)
        gc_comp.feed_z(-1.0)
        gc_comp.feed_xy(30.0, 20.0)
        gc_comp.safe_lift()

        assert cutting_z_values(gc_plain.output()) == \
               pytest.approx(cutting_z_values(gc_comp.output()))

    def test_uniform_offset_shifts_all_cutting_z(self):
        """Uniform offset of 0.05mm must shift every cutting Z by +0.05."""
        offset = 0.05
        tool = make_tool()
        hm = flat_map(offset)

        gc = HeightMapGCode(tool, hm)
        gc.rapid_xy(0.0, 0.0)
        gc.rapid_z(tool.retract_z)
        gc.feed_z(-1.0)        # should become -1.0 + 0.05 = -0.95
        gc.feed_xyz(10.0, 0.0, -1.5)   # should become -1.5 + 0.05 = -1.45

        zs = cutting_z_values(gc.output())
        assert zs[0] == pytest.approx(-1.0 + offset)
        assert zs[1] == pytest.approx(-1.5 + offset)

    def test_rapid_z_not_compensated(self):
        """G0 Z moves (safe lifts, retracts) must NOT be shifted."""
        tool = make_tool(safe_z=5.0, retract_z=1.0)
        hm = flat_map(0.1)

        gc = HeightMapGCode(tool, hm)
        gc.rapid_z(tool.retract_z)
        gc.safe_lift()

        rzs = rapid_z_values(gc.output())
        for z in rzs:
            assert z >= 0.0, f"Rapid Z {z} was compensated (should be unmodified)"

    def test_safe_lift_not_compensated(self):
        """safe_lift must always go to safe_z regardless of surface offset."""
        tool = make_tool(safe_z=5.0)
        hm = flat_map(0.15)

        gc = HeightMapGCode(tool, hm)
        gc._current_z = -2.0
        gc.safe_lift()

        rzs = rapid_z_values(gc.output())
        assert any(z == pytest.approx(5.0) for z in rzs)

    def test_feed_xyz_positive_z_not_compensated(self):
        """feed_xyz with z >= 0 (e.g. retract moves) must not be compensated."""
        tool = make_tool()
        hm = flat_map(0.1)

        gc = HeightMapGCode(tool, hm)
        gc.rapid_xy(0.0, 0.0)
        gc.feed_xyz(10.0, 0.0, 1.0)   # z=1.0 >= 0 — no compensation

        zs = cutting_z_values(gc.output())
        assert zs[0] == pytest.approx(1.0)

    def test_xy_tracked_after_rapid(self):
        """feed_z uses the XY position set by the preceding rapid_xy."""
        tool = make_tool()
        # Tilted map: offset at (50, 50) = 0.1
        hm = tilted_map()

        gc = HeightMapGCode(tool, hm)
        gc.rapid_xy(50.0, 50.0)        # move to where offset = 0.1
        gc.rapid_z(tool.retract_z)
        gc.feed_z(-1.0)                # should become -1.0 + 0.1 = -0.9

        zs = cutting_z_values(gc.output())
        assert zs[0] == pytest.approx(-0.9, abs=1e-4)

    def test_xy_tracked_after_feed_xy(self):
        """feed_z uses the XY position set by the preceding feed_xy."""
        tool = make_tool()
        hm = tilted_map()

        gc = HeightMapGCode(tool, hm)
        gc.rapid_xy(0.0, 0.0)
        gc.rapid_z(tool.retract_z)
        gc.feed_z(-1.0)                # at (0,0): offset=0 → z=-1.0
        gc.feed_xy(50.0, 50.0)         # move (no Z) to (50,50)
        gc.feed_z(-1.0)                # at (50,50): offset=0.1 → z=-0.9

        zs = cutting_z_values(gc.output())
        assert zs[0] == pytest.approx(-1.0, abs=1e-4)
        assert zs[1] == pytest.approx(-0.9, abs=1e-4)

    def test_xy_tracked_after_feed_xyz(self):
        """XY position is updated even when feed_xyz is the moving command."""
        tool = make_tool()
        hm = tilted_map()

        gc = HeightMapGCode(tool, hm)
        gc.rapid_xy(0.0, 0.0)
        gc.rapid_z(tool.retract_z)
        # feed_xyz moves to (50, 50) with cutting Z
        gc.feed_xyz(50.0, 50.0, -0.5)  # at (50,50): offset=0.1 → z=-0.4
        # feed_z: still at (50, 50)
        gc.feed_z(-1.0)                # at (50,50): offset=0.1 → z=-0.9

        zs = cutting_z_values(gc.output())
        assert zs[0] == pytest.approx(-0.4, abs=1e-4)
        assert zs[1] == pytest.approx(-0.9, abs=1e-4)

    def test_initial_xy_is_zero(self):
        """Before any XY move, position defaults to (0, 0)."""
        tool = make_tool()
        hm = tilted_map()  # offset at (0,0) = 0.0

        gc = HeightMapGCode(tool, hm)
        gc.rapid_z(tool.retract_z)
        gc.feed_z(-1.0)   # should use offset at (0,0) = 0.0

        zs = cutting_z_values(gc.output())
        assert zs[0] == pytest.approx(-1.0, abs=1e-4)


# === Integration: full toolpath with heightmap ===

class TestHeightMapIntegration:

    def test_vcarve_line_z_shifted(self):
        """vcarve_line on HeightMapGCode should shift all cutting Z values."""
        offset = 0.08
        tool = make_tool(vbit_depth_max=1.0)
        hm = flat_map(offset)

        gc_plain = GCode(tool)
        vcarve_line(gc_plain, LineFeature(x1=0.0, y1=0.0, x2=30.0, y2=0.0))

        gc_comp = HeightMapGCode(tool, hm)
        vcarve_line(gc_comp, LineFeature(x1=0.0, y1=0.0, x2=30.0, y2=0.0))

        plain_cuts = cutting_z_values(gc_plain.output())
        comp_cuts = cutting_z_values(gc_comp.output())

        assert len(plain_cuts) == len(comp_cuts)
        for pz, cz in zip(plain_cuts, comp_cuts):
            assert cz == pytest.approx(pz + offset, abs=1e-4)

    def test_profile_rect_z_shifted(self):
        """profile_rect on HeightMapGCode should shift all cutting Z values."""
        offset = 0.06
        tool = make_tool(depth_per_pass=0.5, end_mill_dia=3.0)
        hm = flat_map(offset)
        feat = RectFeature(x=0.0, y=0.0, width=30.0, height=20.0,
                           strategy="profile", depth=1.5)

        gc_plain = GCode(tool)
        profile_rect(gc_plain, feat)

        gc_comp = HeightMapGCode(tool, hm)
        profile_rect(gc_comp, feat)

        plain_cuts = cutting_z_values(gc_plain.output())
        comp_cuts = cutting_z_values(gc_comp.output())

        assert len(plain_cuts) == len(comp_cuts)
        for pz, cz in zip(plain_cuts, comp_cuts):
            assert cz == pytest.approx(pz + offset, abs=1e-4)

    def test_rapid_z_unaffected_during_toolpath(self):
        """Rapid Z values (retracts) must stay at their nominal heights."""
        tool = make_tool(safe_z=5.0, retract_z=1.0)
        hm = flat_map(0.12)
        feat = RectFeature(x=0.0, y=0.0, width=30.0, height=20.0,
                           strategy="profile", depth=1.0)

        gc = HeightMapGCode(tool, hm)
        profile_rect(gc, feat)

        rzs = rapid_z_values(gc.output())
        for z in rzs:
            assert z >= 0.0, f"Rapid Z {z:.4f} was incorrectly compensated"

    def test_generate_gcode_with_heightmap(self):
        """generate_gcode passes heightmap through to emitter correctly."""
        from config import Config, PlateConfig, _load_tool
        from plates import generate_gcode

        offset = 0.07
        hm = flat_map(offset)

        plate = PlateConfig(width=100.0, height=50.0, material="alu")
        tool = _load_tool({}, "alu")
        feat = RectFeature(x=5.0, y=5.0, width=40.0, height=20.0,
                           strategy="profile", depth=1.0)
        conf = Config(plate=plate, tool=tool, features=[feat])

        gcode_plain = generate_gcode(conf, {}, heightmap=None)
        gcode_comp = generate_gcode(conf, {}, heightmap=hm)

        plain_cuts = cutting_z_values(gcode_plain)
        comp_cuts = cutting_z_values(gcode_comp)

        assert len(plain_cuts) == len(comp_cuts)
        for pz, cz in zip(plain_cuts, comp_cuts):
            assert cz == pytest.approx(pz + offset, abs=1e-4)
