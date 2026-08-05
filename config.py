"""
config.py — YAML config loading and validation for plates.

Schema:

  plate:
    width: 100.0          # mm
    height: 50.0          # mm
    material: wood        # wood | alu
    border: 2.0           # optional border margin mm (default 0)

  tool:
    vbit_angle: 60        # V-bit included angle in degrees
    vbit_depth_max: 2.0   # max V-carve depth mm (default 3.0)
    end_mill_dia: 3.0     # end mill diameter mm
    depth_per_pass: 0.3   # mm per pass (default 0.3 wood, 0.1 alu)
    safe_z: 5.0           # mm above stock for rapids (default 5.0)
    retract_z: 1.0        # mm above stock between passes (default 1.0)
    spindle_rpm: 10000

  feeds:                  # optional overrides; defaults by material
    xy: 800               # mm/min
    z: 200                # mm/min

  features:
    - type: text
      text: "LABEL"
      x: 50.0             # center X mm (from left)
      y: 25.0             # center Y mm (from bottom)
      align: center       # left | center | right
      font: /path/to/font.ttf
      size: 8.0           # cap height mm
      strategy: vcarve    # vcarve | pocket
      depth: 0.5          # pocket depth mm (ignored for vcarve)

    - type: rect
      x: 5.0
      y: 5.0
      width: 90.0
      height: 40.0
      strategy: profile   # profile | pocket
      depth: 0.5          # mm

    - type: circle
      x: 50.0
      y: 25.0
      diameter: 10.0
      strategy: profile   # profile | pocket
      depth: 0.5          # mm

    - type: line
      x1: 5.0
      y1: 5.0
      x2: 95.0
      y2: 5.0
      strategy: vcarve    # vcarve only for lines

    - type: rounded_rect
      x: 5.0              # left edge
      y: 5.0              # bottom edge
      width: 16.0
      height: 6.0
      sharp_corner: bottom-left  # top-left | top-right | bottom-left | bottom-right
      corner_radius: 3.0  # mm, applied to the three rounded corners (default 3.0)
      strategy: vcarve    # vcarve only
"""

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

# === DEFAULTS BY MATERIAL ===

MATERIAL_DEFAULTS = {
    "wood": {
        "feeds_xy": 800.0,
        "feeds_z": 200.0,
        "depth_per_pass": 0.3,
        "spindle_rpm": 18000,
    },
    "alu": {
        "feeds_xy": 150.0,
        "feeds_z": 50.0,
        "depth_per_pass": 0.1,
        "spindle_rpm": 10000,
    },
}


# === DATACLASSES ===

@dataclass
class PlateConfig:
    width: float
    height: float
    material: Literal["wood", "alu"]
    border: float = 0.0
    swap_xy: bool = False   # swap X and Y in G-code output (for long-axis-Y mounting)


@dataclass
class ToolConfig:
    vbit_angle: float = 60.0        # included angle degrees
    vbit_depth_max: float = 3.0     # max V-carve depth mm
    end_mill_dia: float = 3.0
    depth_per_pass: float = 0.3
    safe_z: float = 5.0
    retract_z: float = 1.0
    spindle_rpm: int = 18000
    feeds_xy: float = 800.0
    feeds_z: float = 200.0
    # Medial axis V-carve tuning
    vcarve_densify: float = -1.0    # centerline densify_distance (-1 = auto)
    vcarve_min_branch: float = -1.0 # centerline min_branch_length (-1 = auto)
    # Tool change position (machine coordinates)
    tool_change_x: float = 110.0
    tool_change_y: float = 5.0

    @property
    def tool_radius(self):
        return self.end_mill_dia / 2.0

    @property
    def vbit_half_angle(self):
        """Half-angle of V-bit in radians (angle from tip to one side)."""
        return math.radians(self.vbit_angle / 2.0)


@dataclass
class TextFeature:
    type: str = "text"
    text: str = ""
    x: float = 0.0
    y: float = 0.0
    align: Literal["left", "center", "right"] = "center"
    font: str = ""
    size: float = 8.0
    strategy: Literal["vcarve", "pocket", "outline", "pocket_vcarve"] = "vcarve"
    depth: float = 0.5
    vcarve_densify: float | None = None    # override tool-level setting
    vcarve_min_branch: float | None = None # override tool-level setting


@dataclass
class RectFeature:
    type: str = "rect"
    x: float = 0.0                  # left edge
    y: float = 0.0                  # bottom edge
    width: float = 10.0
    height: float = 10.0
    strategy: Literal["profile", "pocket"] = "profile"
    depth: float = 0.5


@dataclass
class CircleFeature:
    type: str = "circle"
    x: float = 0.0                  # center
    y: float = 0.0                  # center
    diameter: float = 10.0
    strategy: Literal["profile", "pocket"] = "profile"
    depth: float = 0.5


@dataclass
class LineFeature:
    type: str = "line"
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 10.0
    y2: float = 0.0
    strategy: Literal["vcarve"] = "vcarve"


@dataclass
class RoundedRectFeature:
    """Rounded rectangle with one sharp corner — matches the OLED UI graphical language.

    The sharp corner points toward the panel edge nearest the connector being labelled.
    Combine with a text feature centred at the same position for a labelled box.

    sharp_corner: which corner is left at 90° (all others are rounded).
        "top-left" | "top-right" | "bottom-left" | "bottom-right"

    x, y: bottom-left corner of the rectangle (same convention as RectFeature).
    corner_radius: radius applied to the three rounded corners (default 3.0mm).
    """
    type: str = "rounded_rect"
    x: float = 0.0
    y: float = 0.0
    width: float = 16.0
    height: float = 6.0
    sharp_corner: Literal[
        "top-left", "top-right", "bottom-left", "bottom-right"
    ] = "bottom-left"
    corner_radius: float = 3.0
    strategy: Literal["vcarve"] = "vcarve"


@dataclass
class FrameFeature:
    type: str = "frame"
    corner: int = 61
    edge: int = 88
    collection: str = "vectorian"
    edge_collection: str = "vectorian"
    margin: float = 3.0
    corner_size: float | None = None
    edge_thickness: float | None = None
    tile: bool = False
    tile_h: int | None = None
    tile_v: int | None = None
    corner_raw: str = "bottom-left"
    edge_flip_y: bool = False
    edge_scale: float = 1.0
    strategy: str = "vcarve"


Feature = TextFeature | RectFeature | CircleFeature | LineFeature | RoundedRectFeature | FrameFeature


@dataclass
class Config:
    plate: PlateConfig
    tool: ToolConfig
    features: list[Feature] = field(default_factory=list)
    source_path: Path | None = None


# === LOADING ===

def _load_tool(raw: dict, material: str) -> ToolConfig:
    """Merge material defaults with explicit tool config."""
    defaults = MATERIAL_DEFAULTS[material]
    t = raw.get("tool", {})
    feeds = raw.get("feeds", {})

    return ToolConfig(
        vbit_angle=t.get("vbit_angle", 60.0),
        vbit_depth_max=t.get("vbit_depth_max", 3.0),
        end_mill_dia=t.get("end_mill_dia", 3.0),
        depth_per_pass=t.get("depth_per_pass", defaults["depth_per_pass"]),
        safe_z=t.get("safe_z", 5.0),
        retract_z=t.get("retract_z", 1.0),
        spindle_rpm=t.get("spindle_rpm", defaults["spindle_rpm"]),
        feeds_xy=feeds.get("xy", defaults["feeds_xy"]),
        feeds_z=feeds.get("z", defaults["feeds_z"]),
        vcarve_densify=t.get("vcarve_densify", -1.0),
        vcarve_min_branch=t.get("vcarve_min_branch", -1.0),
        tool_change_x=t.get("tool_change_x", 110.0),
        tool_change_y=t.get("tool_change_y", 5.0),
    )


def _load_feature(raw: dict) -> Feature:
    ftype = raw.get("type", "")
    if ftype == "text":
        return TextFeature(
            text=raw["text"],
            x=float(raw["x"]),
            y=float(raw["y"]),
            align=raw.get("align", "center"),
            font=raw.get("font", ""),
            size=float(raw.get("size", 8.0)),
            strategy=raw.get("strategy", "vcarve"),
            depth=float(raw.get("depth", 0.5)),
            vcarve_densify=float(raw["vcarve_densify"]) if "vcarve_densify" in raw else None,
            vcarve_min_branch=float(raw["vcarve_min_branch"]) if "vcarve_min_branch" in raw else None,
        )
    elif ftype == "rect":
        return RectFeature(
            x=float(raw["x"]),
            y=float(raw["y"]),
            width=float(raw["width"]),
            height=float(raw["height"]),
            strategy=raw.get("strategy", "profile"),
            depth=float(raw.get("depth", 0.5)),
        )
    elif ftype == "circle":
        return CircleFeature(
            x=float(raw["x"]),
            y=float(raw["y"]),
            diameter=float(raw["diameter"]),
            strategy=raw.get("strategy", "profile"),
            depth=float(raw.get("depth", 0.5)),
        )
    elif ftype == "line":
        return LineFeature(
            x1=float(raw["x1"]),
            y1=float(raw["y1"]),
            x2=float(raw["x2"]),
            y2=float(raw["y2"]),
        )
    elif ftype == "rounded_rect":
        return RoundedRectFeature(
            x=float(raw["x"]),
            y=float(raw["y"]),
            width=float(raw["width"]),
            height=float(raw["height"]),
            sharp_corner=raw.get("sharp_corner", "bottom-left"),
            corner_radius=float(raw.get("corner_radius", 3.0)),
        )
    elif ftype == "frame":
        return FrameFeature(
            corner=int(raw.get("corner", 61)),
            edge=int(raw.get("edge", 88)),
            collection=raw.get("collection", "vectorian"),
            edge_collection=raw.get("edge_collection", "vectorian"),
            margin=float(raw.get("margin", 3.0)),
            corner_size=float(raw["corner_size"]) if "corner_size" in raw else None,
            edge_thickness=float(raw["edge_thickness"]) if "edge_thickness" in raw else None,
            tile=bool(raw.get("tile", False)),
            tile_h=int(raw["tile_h"]) if "tile_h" in raw else None,
            tile_v=int(raw["tile_v"]) if "tile_v" in raw else None,
            corner_raw=raw.get("corner_raw", "bottom-left"),
            edge_flip_y=bool(raw.get("edge_flip_y", False)),
            edge_scale=float(raw.get("edge_scale", 1.0)),
            strategy=raw.get("strategy", "vcarve"),
        )
    else:
        raise ValueError(f"Unknown feature type: {ftype!r}")


def load(path: str | Path) -> Config:
    """Load and validate a plate YAML config file."""
    path = Path(path)
    with open(path) as f:
        raw = yaml.safe_load(f)

    # Plate
    p = raw["plate"]
    material = p["material"]
    if material not in MATERIAL_DEFAULTS:
        raise ValueError(f"Unknown material: {material!r}. Choose: {list(MATERIAL_DEFAULTS)}")
    plate = PlateConfig(
        width=float(p["width"]),
        height=float(p["height"]),
        material=material,
        border=float(p.get("border", 0.0)),
        swap_xy=bool(p.get("swap_xy", False)),
    )

    # Tool
    tool = _load_tool(raw, material)

    # Features
    features = [_load_feature(f) for f in raw.get("features", [])]

    # Validate feature positions are within plate
    for i, feat in enumerate(features):
        _validate_feature_bounds(feat, plate, i)

    return Config(plate=plate, tool=tool, features=features, source_path=path)


def _validate_feature_bounds(feat: Feature, plate: PlateConfig, idx: int):
    """Warn if feature center is outside plate bounds."""
    def warn(msg):
        print(f"  WARNING: feature[{idx}] ({feat.type}): {msg}")

    if isinstance(feat, TextFeature):
        max_dim = max(plate.width, plate.height)
        if not (0 <= feat.x <= max_dim):
            warn(f"x={feat.x} outside plate bounds")
        if not (0 <= feat.y <= max_dim):
            warn(f"y={feat.y} outside plate bounds")
    elif isinstance(feat, RectFeature):
        if feat.x + feat.width > plate.width:
            warn(f"rect extends beyond plate width")
        if feat.y + feat.height > plate.height:
            warn(f"rect extends beyond plate height")
    elif isinstance(feat, RoundedRectFeature):
        # rounded_rect can be oriented in either axis — check against the larger
        # plate dimension to avoid false positives for boxes near the back/top edge
        max_dim = max(plate.width, plate.height)
        if feat.x < 0 or feat.x + feat.width > max_dim:
            warn(f"rounded_rect X extent [{feat.x:.1f}, {feat.x + feat.width:.1f}] outside plate bounds")
        if feat.y < 0 or feat.y + feat.height > max_dim:
            warn(f"rounded_rect Y extent [{feat.y:.1f}, {feat.y + feat.height:.1f}] outside plate bounds")
    elif isinstance(feat, CircleFeature):
        r = feat.diameter / 2
        if feat.x - r < 0 or feat.x + r > plate.width:
            warn(f"circle extends beyond plate width")
        if feat.y - r < 0 or feat.y + r > plate.height:
            warn(f"circle extends beyond plate height")
