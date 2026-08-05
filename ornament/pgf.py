"""
ornament/pgf.py — Parser for pgfornament .pgf vector files.

The pgf format used by pgfornament/vectorian is a compact path format:
  \\r x_min y_min x_max y_max   — bounding box (points, Y-up)
  \\i                            — begin
  \\m x y                        — moveto (starts new contour)
  \\l x y                        — lineto
  \\c x1 y1 x2 y2 x y           — cubic bezier curveto
  \\o                            — closepath
  \\s                            — stroke/end marker (ignored)

Output: list of contours in the same format used by layout.py / vcarve.py:
  [("move",  [(x, y)]),
   ("line",  [(x, y)]),
   ("curve", [(cx1,cy1), (cx2,cy2), (x,y)]),
   ("close", []), ...]

Coordinate system: pgf uses Y-up with origin at bottom-left of bounding box.
The caller is responsible for any flipping/rotation/scaling needed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from layout import Contour

# Matches a number including optional sign and decimal point
_NUM = r"[+-]?\d+(?:\.\d*)?"
_TOKEN = re.compile(rf"\\([rimlcos])|({_NUM})")
# Bare bbox line: "  0 0 454 15" with no leading backslash command
_BARE_BBOX = re.compile(rf"^\s*({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s*$")


@dataclass
class PgfOrnament:
    """Parsed pgf ornament: bounding box + contours."""
    x_min: float
    y_min: float
    x_max: float
    y_max: float
    contours: list[Contour]

    @property
    def width(self) -> float:
        return self.x_max - self.x_min

    @property
    def height(self) -> float:
        return self.y_max - self.y_min


def parse(text: str) -> PgfOrnament:
    """Parse pgf ornament text into a PgfOrnament."""
    # Handle bare bbox line (no \\r prefix) on the first non-empty line
    lines = text.splitlines()
    bare_bbox = None
    for line in lines:
        if not line.strip():
            continue
        m = _BARE_BBOX.match(line)
        if m:
            bare_bbox = tuple(float(m.group(i)) for i in range(1, 5))
        break  # only check first non-empty line

    tokens = _tokenize(text)
    it = iter(tokens)

    def num() -> float:
        return float(next(it))

    x_min = y_min = x_max = y_max = 0.0
    has_bbox = bare_bbox is not None
    if has_bbox:
        x_min, y_min, x_max, y_max = bare_bbox

    contours: list[Contour] = []
    current: Contour = []
    all_x: list[float] = []
    all_y: list[float] = []

    def record(x, y):
        all_x.append(x)
        all_y.append(y)

    def flush():
        nonlocal current
        if current:
            contours.append(current)
            current = []

    for tok in it:
        if tok == "r":
            x_min, y_min, x_max, y_max = num(), num(), num(), num()
            has_bbox = True
        elif tok == "i":
            pass
        elif tok == "m":
            flush()
            x, y = num(), num()
            record(x, y)
            current = [("move", [(x, y)])]
        elif tok == "l":
            x, y = num(), num()
            record(x, y)
            current.append(("line", [(x, y)]))
        elif tok == "c":
            x1, y1, x2, y2, x, y = num(), num(), num(), num(), num(), num()
            record(x1, y1); record(x2, y2); record(x, y)
            current.append(("curve", [(x1, y1), (x2, y2), (x, y)]))
        elif tok == "o":
            current.append(("close", []))
            flush()
        elif tok == "s":
            flush()

    flush()

    # Always extend bbox to cover actual path extents.
    # If no bbox was declared, compute entirely from path coords.
    if all_x:
        if has_bbox:
            # Extend declared bbox if paths go beyond it
            x_min = min(x_min, min(all_x))
            y_min = min(y_min, min(all_y))
            x_max = max(x_max, max(all_x))
            y_max = max(y_max, max(all_y))
        else:
            # No declared bbox — use path extents directly
            x_min, y_min = min(all_x), min(all_y)
            x_max, y_max = max(all_x), max(all_y)

    return PgfOrnament(x_min=x_min, y_min=y_min, x_max=x_max, y_max=y_max,
                       contours=contours)


def parse_file(path: str | Path) -> PgfOrnament:
    return parse(Path(path).read_text())


def _tokenize(text: str) -> list[str]:
    """Return list of command letters and number strings."""
    tokens = []
    for m in _TOKEN.finditer(text):
        cmd, num = m.group(1), m.group(2)
        if cmd:
            tokens.append(cmd)
        elif num:
            tokens.append(num)
    return tokens


# === GEOMETRIC TRANSFORMS ===

def _transform_contours(
    contours: list[Contour],
    scale: float,
    dx: float,
    dy: float,
    flip_x: bool = False,
    flip_y: bool = False,
    ref_w: float = 0.0,
    ref_h: float = 0.0,
) -> list[Contour]:
    """Scale, flip and translate contours.

    Flips are applied before translation, around the ornament's own origin.
    ref_w / ref_h are the unscaled ornament dimensions (used for flip offsets).
    """
    def tx(x, y):
        if flip_x:
            x = ref_w - x
        if flip_y:
            y = ref_h - y
        return (x * scale + dx, y * scale + dy)

    result = []
    for contour in contours:
        new: Contour = []
        for seg_type, pts in contour:
            new.append((seg_type, [tx(px, py) for px, py in pts]))
        result.append(new)
    return result


def place(
    ornament: PgfOrnament,
    target_width_mm: float,
    target_height_mm: float | None,
    origin_x: float,
    origin_y: float,
    flip_x: bool = False,
    flip_y: bool = False,
) -> list[Contour]:
    """Place an ornament at (origin_x, origin_y) scaled to target dimensions.

    origin_x, origin_y: bottom-left of the placed ornament in CNC mm coords.
    target_width_mm: desired width in mm.
    target_height_mm: desired height in mm (None = proportional).
    flip_x: mirror horizontally (for right-side corners).
    flip_y: mirror vertically (for top corners).

    pgf Y-axis is already up (same as CNC), so no axis flip needed.
    """
    src_w = ornament.width
    src_h = ornament.height

    scale_x = target_width_mm / src_w if src_w > 0 else 1.0
    if target_height_mm is not None and src_h > 0:
        scale_y = target_height_mm / src_h
    else:
        scale_y = scale_x

    # Use uniform scale (preserve aspect) unless both dims are specified
    # For edges we allow non-uniform stretch (scale_x may differ from scale_y)
    # We apply scale_x to X coords and scale_y to Y coords separately.
    def tx(x, y):
        if flip_x:
            x = src_w - x
        if flip_y:
            y = src_h - y
        # Offset by ornament's own x_min/y_min before scaling
        x -= ornament.x_min
        y -= ornament.y_min
        return (x * scale_x + origin_x, y * scale_y + origin_y)

    result = []
    for contour in ornament.contours:
        new: Contour = []
        for seg_type, pts in contour:
            new.append((seg_type, [tx(px, py) for px, py in pts]))
        result.append(new)
    return result
