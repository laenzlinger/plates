"""
toolpath/heightmap.py — Surface height map compensation for plates.

Loads a grid-based height map (JSON) and provides bilinear interpolation
to compute Z offsets at arbitrary XY positions. A HeightMapGCode subclass
wraps GCode and transparently adds the surface offset to all cutting moves.

Height map JSON format (written by engrave-setup.py in pedalboard-case):
{
  "x_min": -57.0,   "x_max": 57.0,
  "y_min": -90.9,   "y_max": 90.9,
  "cols": 7,        "rows": 11,
  "grid": [
    [z00, z01, ..., z0_cols-1],   # row 0 (y = y_min)
    [z10, z11, ...],              # row 1
    ...                           # row rows-1 (y = y_max)
  ]
}

Grid is in work coordinates (G54 origin), same as plates G-code.
Z values are offsets from the nominal Z=0 surface — positive means
the surface is higher than nominal (tool must go deeper to reach it).

Compensation rule:
  - feed_z(z) and feed_xyz(x, y, z):  add offset when z < 0 (cutting moves)
  - rapid_z, safe_lift:               not compensated (safety moves)
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from config import ToolConfig
from toolpath.common import GCode


class HeightMap:
    """Bilinear interpolation over a rectangular probe grid.

    The grid stores Z offsets relative to the nominal surface (Z=0).
    Positive offset = surface is higher = tool needs to go that much deeper.

    Outside the grid boundary the nearest edge value is used (clamped
    extrapolation). For a flat surface the maximum extrapolation error is
    small — probe grids should always cover the full engraving area.
    """

    def __init__(
        self,
        x_min: float, x_max: float,
        y_min: float, y_max: float,
        grid: list[list[float]],
    ):
        rows = len(grid)
        cols = len(grid[0]) if rows else 0
        if rows < 2 or cols < 2:
            raise ValueError(
                f"Height map grid must be at least 2×2, got {rows}×{cols}"
            )
        if any(len(row) != cols for row in grid):
            raise ValueError("Height map grid rows have inconsistent length")
        if x_min >= x_max:
            raise ValueError(f"x_min ({x_min}) must be less than x_max ({x_max})")
        if y_min >= y_max:
            raise ValueError(f"y_min ({y_min}) must be less than y_max ({y_max})")

        self.x_min = x_min
        self.x_max = x_max
        self.y_min = y_min
        self.y_max = y_max
        self.rows = rows
        self.cols = cols
        self.grid = grid  # grid[row][col], row 0 = y_min, col 0 = x_min

    @classmethod
    def load(cls, path: str | Path) -> "HeightMap":
        """Load a height map from a JSON file."""
        with open(path) as f:
            data = json.load(f)
        required = ("x_min", "x_max", "y_min", "y_max", "cols", "rows", "grid")
        missing = [k for k in required if k not in data]
        if missing:
            raise ValueError(f"Height map JSON missing keys: {missing}")
        hm = cls(
            x_min=float(data["x_min"]),
            x_max=float(data["x_max"]),
            y_min=float(data["y_min"]),
            y_max=float(data["y_max"]),
            grid=[[float(z) for z in row] for row in data["grid"]],
        )
        if hm.rows != int(data["rows"]) or hm.cols != int(data["cols"]):
            raise ValueError(
                f"Height map grid size {hm.rows}×{hm.cols} "
                f"does not match declared {data['rows']}×{data['cols']}"
            )
        return hm

    def z_offset(self, x: float, y: float) -> float:
        """Bilinear interpolation of Z offset at (x, y).

        Clamps to grid boundary — no extrapolation beyond the edge values.
        Returns the Z offset to ADD to a cutting depth.
        """
        # Normalise to grid indices [0, cols-1] and [0, rows-1]
        tx = (x - self.x_min) / (self.x_max - self.x_min) * (self.cols - 1)
        ty = (y - self.y_min) / (self.y_max - self.y_min) * (self.rows - 1)

        # Clamp to valid range
        tx = max(0.0, min(tx, self.cols - 1))
        ty = max(0.0, min(ty, self.rows - 1))

        # Integer cell indices
        col0 = int(math.floor(tx))
        row0 = int(math.floor(ty))
        col1 = min(col0 + 1, self.cols - 1)
        row1 = min(row0 + 1, self.rows - 1)

        # Fractional parts
        fx = tx - col0
        fy = ty - row0

        # Bilinear interpolation
        z00 = self.grid[row0][col0]
        z01 = self.grid[row0][col1]
        z10 = self.grid[row1][col0]
        z11 = self.grid[row1][col1]

        return (
            z00 * (1 - fx) * (1 - fy)
            + z01 * fx       * (1 - fy)
            + z10 * (1 - fx) * fy
            + z11 * fx       * fy
        )

    @property
    def max_deviation(self) -> float:
        """Maximum absolute Z offset across the grid (diagnostic)."""
        return max(abs(z) for row in self.grid for z in row)

    @property
    def mean_offset(self) -> float:
        """Mean Z offset across the grid (diagnostic)."""
        flat = [z for row in self.grid for z in row]
        return sum(flat) / len(flat)


class HeightMapGCode(GCode):
    """GCode emitter with transparent surface height map compensation.

    Drop-in replacement for GCode. All cutting moves (feed_z, feed_xyz
    with z < 0) are shifted by the surface offset at the current XY
    position. Safe moves (rapid_z, safe_lift) are not affected.

    The current XY position is tracked so that feed_z (Z-only moves)
    can look up the correct offset without knowing the XY explicitly.
    """

    def __init__(self, tool: ToolConfig, heightmap: HeightMap):
        super().__init__(tool)
        self.heightmap = heightmap
        self._current_x: float = 0.0
        self._current_y: float = 0.0

    # === XY TRACKING ===
    # Override all moves that change XY to keep _current_x/_current_y up to date.

    def rapid_xy(self, x: float, y: float):
        self._current_x = x
        self._current_y = y
        super().rapid_xy(x, y)

    def feed_xy(self, x: float, y: float, f: float | None = None):
        self._current_x = x
        self._current_y = y
        super().feed_xy(x, y, f)

    def feed_xyz(self, x: float, y: float, z: float, f: float | None = None):
        self._current_x = x
        self._current_y = y
        # Only compensate cutting moves (z < 0)
        if z < 0:
            z = z + self.heightmap.z_offset(x, y)
        super().feed_xyz(x, y, z, f)

    def feed_z(self, z: float, f: float | None = None):
        # Only compensate cutting moves (z < 0)
        if z < 0:
            z = z + self.heightmap.z_offset(self._current_x, self._current_y)
        super().feed_z(z, f)

    # rapid_z and safe_lift are intentionally NOT overridden — safety moves
    # must always reach their nominal heights regardless of surface variation.
