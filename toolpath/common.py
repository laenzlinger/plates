"""
toolpath/common.py — Shared G-code emission primitives.

All moves in mm. Z=0 = top of stock, Z negative = into material.
Coordinates: X right, Y up (standard CNC convention).
"""

import math
from config import ToolConfig


class GCode:
    """G-code emitter with safe-move helpers."""

    def __init__(self, tool: ToolConfig):
        self.tool = tool
        self.lines: list[str] = []
        self._current_z: float = tool.safe_z   # track Z to avoid redundant lifts
        self._modal_f: float | None = None      # track feed rate modal state

    # === EMISSION ===

    def emit(self, line: str = ""):
        self.lines.append(line)

    def comment(self, text: str):
        self.emit(f"({text})")

    def output(self) -> str:
        return "\n".join(self.lines)

    # === MOVES ===

    def safe_lift(self):
        """Lift to safe_z if not already there."""
        if self._current_z < self.tool.safe_z:
            self.emit(f"G0 Z{self.tool.safe_z:.3f}")
            self._current_z = self.tool.safe_z

    def rapid_xy(self, x: float, y: float):
        """Safe rapid to XY: lift first, then move."""
        self.safe_lift()
        self.emit(f"G0 X{x:.3f} Y{y:.3f}")

    def rapid_z(self, z: float):
        self.emit(f"G0 Z{z:.3f}")
        self._current_z = z

    def feed_xy(self, x: float, y: float, f: float | None = None):
        feed = f or self.tool.feeds_xy
        if feed != self._modal_f:
            self.emit(f"G1 X{x:.3f} Y{y:.3f} F{feed:.0f}")
            self._modal_f = feed
        else:
            self.emit(f"G1 X{x:.3f} Y{y:.3f}")

    def feed_xyz(self, x: float, y: float, z: float, f: float | None = None):
        feed = f or self.tool.feeds_xy
        if feed != self._modal_f:
            self.emit(f"G1 X{x:.3f} Y{y:.3f} Z{z:.3f} F{feed:.0f}")
            self._modal_f = feed
        else:
            self.emit(f"G1 X{x:.3f} Y{y:.3f} Z{z:.3f}")
        self._current_z = z

    def feed_z(self, z: float, f: float | None = None):
        feed = f or self.tool.feeds_z
        if feed != self._modal_f:
            self.emit(f"G1 Z{z:.3f} F{feed:.0f}")
            self._modal_f = feed
        else:
            self.emit(f"G1 Z{z:.3f}")
        self._current_z = z

    def arc_cw(self, i: float, j: float, z: float | None = None, f: float | None = None):
        """G2 arc with center offset I, J. Optional helical Z."""
        feed = f or self.tool.feeds_xy
        parts = [f"G2 I{i:.3f} J{j:.3f}"]
        if z is not None:
            parts.append(f"Z{z:.3f}")
            self._current_z = z
        if feed != self._modal_f:
            parts.append(f"F{feed:.0f}")
            self._modal_f = feed
        self.emit(" ".join(parts))

    # === HELICAL ENTRY ===

    def helical_circle(self, cx: float, cy: float, radius: float, total_depth: float):
        """Cut a full circle by helical interpolation.

        Starts at 3 o'clock (cx+radius, cy), descends to -total_depth.
        Leaves one full spring pass at depth.
        """
        t = self.tool
        cut_r = radius  # toolpath radius (caller handles tool offset)

        start_x = cx + cut_r
        start_y = cy
        self.rapid_xy(start_x, start_y)
        self.rapid_z(t.retract_z)

        n_passes = math.ceil(total_depth / t.depth_per_pass)
        current_z = 0.0

        for _ in range(n_passes):
            next_z = current_z - t.depth_per_pass
            if next_z < -total_depth:
                next_z = -total_depth
            self.arc_cw(-cut_r, 0, z=next_z)
            current_z = next_z

        # Spring pass at full depth
        self.arc_cw(-cut_r, 0)
        self.safe_lift()

    # === SPIRAL RECTANGLE ENTRY ===

    def spiral_rect(self, cx: float, cy: float, hw: float, hh: float, total_depth: float):
        """Cut a rectangle by continuous spiral descent.

        hw, hh: half-width and half-height of toolpath rectangle
        (caller subtracts tool radius for profiles, or uses full size for pockets).
        Distributes Z evenly across 4 sides per pass.
        """
        t = self.tool
        start_x = cx
        start_y = cy - hh

        self.rapid_xy(start_x, start_y)
        self.rapid_z(t.retract_z)

        n_passes = math.ceil(total_depth / t.depth_per_pass)
        current_z = 0.0

        for _ in range(n_passes):
            next_z = current_z - t.depth_per_pass
            if next_z < -total_depth:
                next_z = -total_depth
            dz = (next_z - current_z) / 4.0

            self.feed_xyz(cx + hw, cy - hh, current_z + dz * 1)
            self.feed_xyz(cx + hw, cy + hh, current_z + dz * 2)
            self.feed_xyz(cx - hw, cy + hh, current_z + dz * 3)
            self.feed_xyz(cx - hw, cy - hh, current_z + dz * 4)
            current_z = next_z

        # Spring pass at full depth
        self.feed_xy(cx + hw, cy - hh)
        self.feed_xy(cx + hw, cy + hh)
        self.feed_xy(cx - hw, cy + hh)
        self.feed_xy(cx - hw, cy - hh)
        self.feed_xy(cx,      cy - hh)
        self.safe_lift()

    # === HEADER / FOOTER ===

    def header(self, title: str, material: str):
        self.comment(title)
        self.comment(f"Material: {material}")
        self.comment(f"Tool: {self.tool.end_mill_dia}mm end mill, V-bit {self.tool.vbit_angle}deg")
        self.comment(f"Feed XY: {self.tool.feeds_xy} mm/min  Z: {self.tool.feeds_z} mm/min")
        self.emit()
        self.emit("G21")       # mm
        self.emit("G90")       # absolute
        self.emit("G17")       # XY plane
        self.emit()
        self.emit(f"M3 S{self.tool.spindle_rpm}")
        self.emit("G4 P2")     # spindle spin-up
        self.emit()

    def footer(self):
        self.emit()
        self.safe_lift()
        self.emit("M5")
        self.emit("G0 X0 Y0")
        self.emit("M2")
