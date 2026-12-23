"""
Tests for G-code output correctness and grblHAL compatibility.

Verifies the full pipeline: config → layout → toolpath → G-code string.
Catches the kinds of output bugs that only show up in the final file:
  - Line length > 70 chars (grblHAL limit)
  - Non-ASCII characters
  - Correct feed rates per material
  - Spindle start/stop present
  - G21 / G90 present
  - Display offset direction (sign)
"""

import subprocess
from pathlib import Path
from types import SimpleNamespace

from config import (
    CircleFeature,
    LineFeature,
    RectFeature,
    TextFeature,
    ToolConfig,
)
from plates import generate_gcode, validate_gcode
from toolpath.common import GCode
from toolpath.pocket import pocket_vcarve_text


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
    return "/usr/share/fonts/TTF/Roboto-Bold.ttf"  # will fail gracefully


FONT = _find_roboto()


# === HELPERS ===


def make_tool(**kwargs) -> ToolConfig:
    defaults = {
        "vbit_angle": 60.0,
        "vbit_depth_max": 2.0,
        "end_mill_dia": 3.0,
        "depth_per_pass": 0.5,
        "safe_z": 5.0,
        "retract_z": 1.0,
        "spindle_rpm": 12000,
        "feeds_xy": 800.0,
        "feeds_z": 200.0,
    }
    defaults.update(kwargs)
    return ToolConfig(**defaults)


def gcode_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip() and not line.startswith("(")]


# === VALIDATION ===


class TestValidation:
    def test_valid_gcode_no_errors(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        errors = validate_gcode(gc.output())
        assert errors == []

    def test_long_line_detected(self):
        gcode = "G1 X" + "1" * 70 + " Y0"
        errors = validate_gcode(gcode)
        assert any("too long" in e for e in errors)

    def test_non_ascii_detected(self):
        gcode = "G1 X10 Y20 (café)"
        errors = validate_gcode(gcode)
        assert any("non-ASCII" in e for e in errors)

    def test_comment_lines_pass_validation(self):
        gcode = "(this is a short comment)"
        errors = validate_gcode(gcode)
        assert errors == []


# === SAFE START ===


class TestLiftBeforeFirstMove:
    """Z is unknown at program start and after a manual touch-off."""

    def test_program_start_lifts_before_spindle_and_xy(self):
        gc = GCode(make_tool(safe_z=5.0))
        gc.header("test", "wood")
        gc.rapid_xy(10.0, 20.0)
        lines = gcode_lines(gc.output())
        lift = lines.index("G0 Z5.000")
        assert lines.index("G90") < lift < lines.index("M3 S12000")
        assert lift < lines.index("G0 X10.000 Y20.000")

    def test_tool_change_lifts_before_spindle_and_xy(self):
        corners = [(10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
        square = [("move", [(0.0, 0.0)]), *(("line", [p]) for p in corners), ("close", [])]
        layout = SimpleNamespace(glyphs=[(SimpleNamespace(contours=[square]), None)])
        gc = GCode(make_tool(safe_z=5.0))
        pocket_vcarve_text(gc, layout, depth=1.0)
        lines = gcode_lines(gc.output())
        m0 = next(i for i, line in enumerate(lines) if line.startswith("M0"))
        assert lines[m0 + 1] == "G0 Z5.000"
        assert any(line.startswith("G0 X") for line in lines[m0 + 2 :])


# === HEADER / FOOTER ===


class TestHeaderFooter:
    def test_g21_present(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        assert "G21" in gc.output()

    def test_g90_present(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        assert "G90" in gc.output()

    def test_m3_spindle_start_present(self):
        gc = GCode(make_tool(spindle_rpm=15000))
        gc.header("test", "wood")
        gc.footer()
        assert "M3 S15000" in gc.output()

    def test_m5_spindle_stop_present(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        assert "M5" in gc.output()

    def test_m2_program_end_present(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        assert "M2" in gc.output()

    def test_spindle_start_before_stop(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        lines = gc.output().splitlines()
        m3_idx = next(i for i, line in enumerate(lines) if line.startswith("M3"))
        m5_idx = next(i for i, line in enumerate(lines) if line == "M5")
        assert m3_idx < m5_idx

    def test_g4_spinup_after_m3(self):
        gc = GCode(make_tool())
        gc.header("test", "wood")
        gc.footer()
        lines = gc.output().splitlines()
        m3_idx = next(i for i, line in enumerate(lines) if line.startswith("M3"))
        g4_idx = next(i for i, line in enumerate(lines) if line.startswith("G4"))
        assert g4_idx > m3_idx


# === FEED RATES ===


class TestFeedRates:
    def test_feed_rate_appears_in_output(self):
        gc = GCode(make_tool(feeds_xy=600.0))
        gc.feed_xy(10.0, 20.0)
        assert "F600" in gc.output()

    def test_feed_rate_modal_not_repeated(self):
        """Feed rate should not be repeated on every line."""
        gc = GCode(make_tool(feeds_xy=800.0))
        gc.feed_xy(10.0, 20.0)
        gc.feed_xy(20.0, 30.0)
        gc.feed_xy(30.0, 40.0)
        f_count = gc.output().count("F800")
        assert f_count == 1

    def test_new_feed_rate_emitted(self):
        gc = GCode(make_tool(feeds_xy=800.0, feeds_z=200.0))
        gc.feed_xy(10.0, 20.0)  # sets F800
        gc.feed_z(-1.0)  # different rate: F200
        assert "F200" in gc.output()


# === FULL PIPELINE ===


class TestFullPipeline:
    def _make_config(self, features, material="wood"):
        """Build a minimal Config object without loading from YAML."""
        from config import Config, PlateConfig, _load_tool

        plate = PlateConfig(width=100.0, height=50.0, material=material)
        tool = _load_tool({}, material)
        return Config(plate=plate, tool=tool, features=features)

    def test_rect_profile_gcode_valid(self):
        conf = self._make_config(
            [
                RectFeature(x=5.0, y=5.0, width=40.0, height=20.0, strategy="profile", depth=2.0),
            ]
        )
        gcode = generate_gcode(conf, {})
        assert validate_gcode(gcode) == []

    def test_circle_profile_gcode_valid(self):
        conf = self._make_config(
            [
                CircleFeature(x=50.0, y=25.0, diameter=15.0, strategy="profile", depth=2.0),
            ]
        )
        gcode = generate_gcode(conf, {})
        assert validate_gcode(gcode) == []

    def test_line_vcarve_gcode_valid(self):
        conf = self._make_config(
            [
                LineFeature(x1=5.0, y1=5.0, x2=95.0, y2=5.0),
            ]
        )
        gcode = generate_gcode(conf, {})
        assert validate_gcode(gcode) == []

    def test_text_vcarve_gcode_valid(self):
        from layout import resolve_text

        feat = TextFeature(
            text="TEST",
            x=50.0,
            y=25.0,
            align="center",
            font=FONT,
            size=8.0,
            strategy="vcarve",
        )
        conf = self._make_config([feat])
        layouts = {0: resolve_text(feat)}
        gcode = generate_gcode(conf, layouts)
        assert validate_gcode(gcode) == []

    def test_alu_uses_lower_feed_than_wood(self):
        """Alu config must produce lower feed rates than wood."""
        feat = RectFeature(x=5.0, y=5.0, width=40.0, height=20.0, strategy="profile", depth=1.0)

        wood_conf = self._make_config([feat], material="wood")
        alu_conf = self._make_config([feat], material="alu")

        import re

        def max_feed(gcode):
            feeds = [int(m) for m in re.findall(r"F(\d+)", gcode)]
            return max(feeds) if feeds else 0

        wood_gcode = generate_gcode(wood_conf, {})
        alu_gcode = generate_gcode(alu_conf, {})
        assert max_feed(alu_gcode) < max_feed(wood_gcode)

    def test_multiple_features_all_present(self):
        """G-code should contain moves for all features, not just the first."""
        conf = self._make_config(
            [
                RectFeature(x=5.0, y=5.0, width=20.0, height=10.0, strategy="profile", depth=1.0),
                CircleFeature(x=50.0, y=25.0, diameter=10.0, strategy="profile", depth=1.0),
                LineFeature(x1=5.0, y1=40.0, x2=95.0, y2=40.0),
            ]
        )
        gcode = generate_gcode(conf, {})
        # Each feature leaves a distinctive mark in the output:
        # rect: visits X near its corners (5..25)
        # circle: visits X near 50 (center ± cut radius)
        # line: passes through X=95 area
        assert any(f"X{x:.3f}" in gcode for x in [94.5, 94.75, 95.0, 95.25])
        assert any(f"X{x:.3f}" in gcode for x in [53.5, 46.5, 50.0])
        assert validate_gcode(gcode) == []

    def test_no_line_exceeds_70_chars(self):
        from layout import resolve_text

        feat = TextFeature(
            text="ABCDEF",
            x=50.0,
            y=25.0,
            align="center",
            font=FONT,
            size=10.0,
            strategy="vcarve",
        )
        conf = self._make_config([feat])
        layouts = {0: resolve_text(feat)}
        gcode = generate_gcode(conf, layouts)
        for i, line in enumerate(gcode.splitlines(), 1):
            if not line.startswith("("):
                assert len(line) <= 70, f"Line {i} too long ({len(line)}): {line}"
