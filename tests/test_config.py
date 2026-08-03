"""
Tests for config.py — loading, validation, material defaults.
"""

import math
import textwrap
from pathlib import Path

import pytest
import yaml

from config import (
    CircleFeature,
    Config,
    LineFeature,
    MATERIAL_DEFAULTS,
    PlateConfig,
    RectFeature,
    TextFeature,
    ToolConfig,
    load,
    _load_feature,
    _load_tool,
)


# === FIXTURES ===

@pytest.fixture
def minimal_yaml(tmp_path):
    """Write a minimal valid YAML and return its path."""
    def _write(content):
        p = tmp_path / "plate.yaml"
        p.write_text(textwrap.dedent(content))
        return str(p)
    return _write


# === PLATE ===

def test_load_plate_dimensions(minimal_yaml):
    path = minimal_yaml("""
        plate:
          width: 100.0
          height: 50.0
          material: wood
        features: []
    """)
    conf = load(path)
    assert conf.plate.width == 100.0
    assert conf.plate.height == 50.0


def test_load_plate_border_default(minimal_yaml):
    path = minimal_yaml("""
        plate:
          width: 80.0
          height: 30.0
          material: wood
        features: []
    """)
    conf = load(path)
    assert conf.plate.border == 0.0


def test_load_plate_border_explicit(minimal_yaml):
    path = minimal_yaml("""
        plate:
          width: 80.0
          height: 30.0
          material: alu
          border: 3.5
        features: []
    """)
    conf = load(path)
    assert conf.plate.border == 3.5


def test_load_unknown_material_raises(minimal_yaml):
    path = minimal_yaml("""
        plate:
          width: 80.0
          height: 30.0
          material: steel
        features: []
    """)
    with pytest.raises(ValueError, match="Unknown material"):
        load(path)


# === MATERIAL DEFAULTS ===

def test_wood_defaults():
    tool = _load_tool({}, "wood")
    d = MATERIAL_DEFAULTS["wood"]
    assert tool.feeds_xy == d["feeds_xy"]
    assert tool.feeds_z == d["feeds_z"]
    assert tool.depth_per_pass == d["depth_per_pass"]
    assert tool.spindle_rpm == d["spindle_rpm"]


def test_alu_defaults():
    tool = _load_tool({}, "alu")
    d = MATERIAL_DEFAULTS["alu"]
    assert tool.feeds_xy == d["feeds_xy"]
    assert tool.feeds_z == d["feeds_z"]
    assert tool.depth_per_pass == d["depth_per_pass"]
    assert tool.spindle_rpm == d["spindle_rpm"]


def test_alu_feeds_lower_than_wood():
    wood = _load_tool({}, "wood")
    alu = _load_tool({}, "alu")
    assert alu.feeds_xy < wood.feeds_xy
    assert alu.feeds_z < wood.feeds_z
    assert alu.depth_per_pass < wood.depth_per_pass


def test_tool_explicit_overrides_material_default():
    raw = {"tool": {"feeds_xy": 999.0}, "feeds": {"xy": 999.0}}
    tool = _load_tool(raw, "wood")
    assert tool.feeds_xy == 999.0


def test_tool_vbit_angle_default():
    tool = _load_tool({}, "wood")
    assert tool.vbit_angle == 60.0


def test_tool_vbit_half_angle():
    tool = _load_tool({"tool": {"vbit_angle": 90.0}}, "wood")
    assert math.isclose(tool.vbit_half_angle, math.radians(45.0))


def test_tool_radius():
    tool = _load_tool({"tool": {"end_mill_dia": 4.0}}, "wood")
    assert tool.tool_radius == 2.0


# === FEATURES ===

def test_load_text_feature():
    raw = {
        "type": "text",
        "text": "HELLO",
        "x": 10.0,
        "y": 20.0,
        "font": "/some/font.ttf",
        "size": 6.0,
        "strategy": "vcarve",
    }
    feat = _load_feature(raw)
    assert isinstance(feat, TextFeature)
    assert feat.text == "HELLO"
    assert feat.x == 10.0
    assert feat.size == 6.0
    assert feat.strategy == "vcarve"


def test_load_text_feature_defaults():
    raw = {"type": "text", "text": "X", "x": 5.0, "y": 5.0}
    feat = _load_feature(raw)
    assert feat.align == "center"
    assert feat.strategy == "vcarve"
    assert feat.size == 8.0


def test_load_rect_feature():
    raw = {"type": "rect", "x": 1.0, "y": 2.0, "width": 30.0, "height": 10.0,
           "strategy": "pocket", "depth": 1.5}
    feat = _load_feature(raw)
    assert isinstance(feat, RectFeature)
    assert feat.width == 30.0
    assert feat.depth == 1.5
    assert feat.strategy == "pocket"


def test_load_circle_feature():
    raw = {"type": "circle", "x": 50.0, "y": 25.0, "diameter": 8.0,
           "strategy": "profile", "depth": 2.0}
    feat = _load_feature(raw)
    assert isinstance(feat, CircleFeature)
    assert feat.diameter == 8.0


def test_load_line_feature():
    raw = {"type": "line", "x1": 0.0, "y1": 0.0, "x2": 10.0, "y2": 0.0}
    feat = _load_feature(raw)
    assert isinstance(feat, LineFeature)
    assert feat.x2 == 10.0


def test_load_unknown_feature_raises():
    with pytest.raises(ValueError, match="Unknown feature type"):
        _load_feature({"type": "polygon"})


def test_feature_count(minimal_yaml):
    path = minimal_yaml("""
        plate:
          width: 80.0
          height: 30.0
          material: wood
        features:
          - type: line
            x1: 0
            y1: 0
            x2: 10
            y2: 0
          - type: circle
            x: 40
            y: 15
            diameter: 5
            depth: 1
    """)
    conf = load(path)
    assert len(conf.features) == 2


def test_source_path_set(minimal_yaml):
    path = minimal_yaml("""
        plate:
          width: 80.0
          height: 30.0
          material: wood
        features: []
    """)
    conf = load(path)
    assert conf.source_path == Path(path)
