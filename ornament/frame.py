"""
ornament/frame.py — Compose corner + edge ornaments into a complete frame.

Given a plate and a FrameFeature config, produces a list of contours
(same format as layout.py) representing the full frame. The caller
passes these to vcarve.vcarve_contours() for G-code and to preview.py
for SVG rendering.

Frame anatomy (bottom-left origin):

  TL ──── top edge (tiled/stretched) ──── TR
  │                                        │
  left edge                           right edge
  (vertical)                         (vertical)
  │                                        │
  BL ──── bot edge (tiled/stretched) ──── BR

Corner size is determined by corner_size_mm (or auto-derived from the
ornament's natural aspect). Edge pieces fill the remaining space.

Tiling vs stretching:
  tile=True  — repeat the edge piece at natural size, centred between corners
  tile=False — stretch a single edge piece to fill the gap (default)

For V-carving, stretching looks better since the tool follows the scaled
outline. Tiling works well for simple rules (46–48).
"""

from __future__ import annotations
import math
from dataclasses import dataclass, field
from typing import Literal

from layout import Contour
from ornament import catalog
from ornament.pgf import place


@dataclass
class FrameConfig:
    """All parameters for a frame feature."""
    corner: int = catalog.DEFAULT_CORNER
    edge: int = catalog.DEFAULT_EDGE
    margin: float = 3.0
    corner_size: float | None = None
    edge_thickness: float | None = None
    tile: bool = False
    tile_h: int | None = None
    tile_v: int | None = None
    corner_raw: str = "bottom-left"  # which corner the raw file represents:
                                     # "bottom-left" | "top-left" | "bottom-right" | "top-right"
    edge_flip_y: bool = False        # flip edge ornament vertically
    edge_scale: float = 1.0          # scale edge tile to this fraction of the gap (0.4 = 40% of gap)
    strategy: Literal["vcarve"] = "vcarve"


def build_frame(
    plate_width: float,
    plate_height: float,
    cfg: FrameConfig,
) -> list[Contour]:
    """Return all contours for a complete ornamental frame.

    Coordinate system: X right, Y up, origin = bottom-left of plate.
    """
    # Load ornaments
    corner_orn = catalog.get(cfg.corner)
    edge_orn = catalog.get(cfg.edge)

    m = cfg.margin

    # Frame outer rectangle (inside margin)
    frame_x0 = m
    frame_y0 = m
    frame_x1 = plate_width - m
    frame_y1 = plate_height - m
    frame_w = frame_x1 - frame_x0
    frame_h = frame_y1 - frame_y0

    # Corner size: use provided value, or derive from ornament aspect
    if cfg.corner_size is not None:
        corner_w = cfg.corner_size
        corner_h = cfg.corner_size
    else:
        # Auto: scale corner to fit ~20% of the shorter frame dimension
        auto = min(frame_w, frame_h) * 0.20
        aspect = corner_orn.width / corner_orn.height if corner_orn.height > 0 else 1.0
        corner_w = auto * aspect
        corner_h = auto

    # Edge thickness: use provided value, or derive from edge ornament aspect
    edge_natural_h = edge_orn.height  # pgf units
    edge_natural_w = edge_orn.width

    if cfg.edge_thickness is not None:
        edge_h = cfg.edge_thickness   # for horizontal edges (top/bottom)
        edge_v_w = cfg.edge_thickness # for vertical edges (left/right)
    else:
        # Auto: scale edge thickness to match corner thickness
        # Use corner_h as reference for horizontal edges
        edge_h = corner_h * (edge_natural_h / corner_orn.height) if corner_orn.height > 0 else corner_h * 0.3
        edge_h = min(edge_h, corner_h * 0.6)   # cap at 60% of corner height
        edge_h = max(edge_h, 1.0)              # minimum 1mm
        edge_v_w = edge_h                       # square cross-section

    contours: list[Contour] = []

    # === CORNERS ===
    # Determine base flips from corner_raw orientation
    # We need: BL=no flip, BR=flip_x, TL=flip_y, TR=flip_x+flip_y
    # If raw file is not BL, we adjust all four accordingly
    raw = cfg.corner_raw
    base_fx = raw in ("bottom-right", "top-right")
    base_fy = raw in ("top-left", "top-right")

    def corner_flips(want_fx, want_fy):
        return (want_fx ^ base_fx, want_fy ^ base_fy)

    bl_fx, bl_fy = corner_flips(False, False)
    br_fx, br_fy = corner_flips(True,  False)
    tl_fx, tl_fy = corner_flips(False, True)
    tr_fx, tr_fy = corner_flips(True,  True)

    contours += place(corner_orn, corner_w, corner_h,
                      origin_x=frame_x0, origin_y=frame_y0,
                      flip_x=bl_fx, flip_y=bl_fy)
    contours += place(corner_orn, corner_w, corner_h,
                      origin_x=frame_x1 - corner_w, origin_y=frame_y0,
                      flip_x=br_fx, flip_y=br_fy)
    contours += place(corner_orn, corner_w, corner_h,
                      origin_x=frame_x0, origin_y=frame_y1 - corner_h,
                      flip_x=tl_fx, flip_y=tl_fy)
    contours += place(corner_orn, corner_w, corner_h,
                      origin_x=frame_x1 - corner_w, origin_y=frame_y1 - corner_h,
                      flip_x=tr_fx, flip_y=tr_fy)

    # === EDGES ===
    # Gap between corners along each axis
    gap_x = frame_w - 2 * corner_w
    gap_y = frame_h - 2 * corner_h

    if gap_x > 0 and cfg.tile_h != 0:
        if cfg.tile:
            contours += _tile_edge_h(edge_orn, edge_h, gap_x,
                                     x0=frame_x0 + corner_w, y0=frame_y0,
                                     n_tiles=cfg.tile_h, edge_scale=cfg.edge_scale)
            contours += _tile_edge_h(edge_orn, edge_h, gap_x,
                                     x0=frame_x0 + corner_w,
                                     y0=frame_y1 - edge_h,
                                     n_tiles=cfg.tile_h, edge_scale=cfg.edge_scale)
        else:
            contours += place(edge_orn, gap_x, edge_h,
                              origin_x=frame_x0 + corner_w, origin_y=frame_y0,
                              flip_y=cfg.edge_flip_y)
            contours += place(edge_orn, gap_x, edge_h,
                              origin_x=frame_x0 + corner_w,
                              origin_y=frame_y1 - edge_h,
                              flip_y=not cfg.edge_flip_y)

    if gap_y > 0 and cfg.tile_v != 0:
        if cfg.tile:
            contours += _tile_edge_v(edge_orn, edge_v_w, gap_y,
                                     x0=frame_x0, y0=frame_y0 + corner_h,
                                     n_tiles=cfg.tile_v)
            contours += _tile_edge_v(edge_orn, edge_v_w, gap_y,
                                     x0=frame_x1 - edge_v_w,
                                     y0=frame_y0 + corner_h,
                                     n_tiles=cfg.tile_v)
        else:
            contours += _place_edge_v(edge_orn, edge_v_w, gap_y,
                                      x0=frame_x0, y0=frame_y0 + corner_h)
            contours += _place_edge_v(edge_orn, edge_v_w, gap_y,
                                      x0=frame_x1 - edge_v_w,
                                      y0=frame_y0 + corner_h,
                                      flip=True)

    return contours


def _place_edge_v(
    orn,
    width_mm: float,
    height_mm: float,
    x0: float,
    y0: float,
    flip: bool = False,
) -> list[Contour]:
    """Place an edge ornament rotated 90° for vertical use.

    Achieved by swapping the ornament's X and Y axes:
    pgf X → CNC Y,  pgf Y → CNC X
    """
    src_w = orn.width
    src_h = orn.height
    if src_w == 0 or src_h == 0:
        return []

    scale_x = width_mm / src_h   # pgf Y maps to CNC X
    scale_y = height_mm / src_w  # pgf X maps to CNC Y

    def tx(px, py):
        # Rotate 90° CCW: new_x = -py, new_y = px  (then scale + translate)
        if flip:
            return (py * scale_x + x0, (src_w - px) * scale_y + y0)
        return ((src_h - py) * scale_x + x0, px * scale_y + y0)

    result = []
    for contour in orn.contours:
        new: Contour = []
        for seg_type, pts in contour:
            new.append((seg_type, [tx(px - orn.x_min, py - orn.y_min)
                                   for px, py in pts]))
        result.append(new)
    return result


def _tile_edge_h(
    orn,
    height_mm: float,
    gap_mm: float,
    x0: float,
    y0: float,
    n_tiles: int | None = None,
    edge_scale: float = 1.0,
) -> list[Contour]:
    """Tile horizontal edge pieces across gap_mm, centred."""
    if orn.width == 0:
        return []
    scale = height_mm / orn.height if orn.height > 0 else 1.0
    piece_w = orn.width * scale

    if piece_w > gap_mm:
        scale = gap_mm / orn.width
        piece_w = gap_mm
        height_mm = orn.height * scale

    n = n_tiles if n_tiles is not None else max(1, int(gap_mm / piece_w))
    # Scale piece width by edge_scale, then centre in gap
    piece_w = (gap_mm / n) * edge_scale
    height_mm = orn.height * (piece_w / orn.width)
    cell_w = gap_mm / n
    cell_offset = (cell_w - piece_w) / 2.0  # centre each tile in its cell

    contours = []
    for i in range(n):
        contours += place(orn, piece_w, height_mm,
                          origin_x=x0 + i * cell_w + cell_offset, origin_y=y0)
    return contours


def _tile_edge_v(
    orn,
    width_mm: float,
    gap_mm: float,
    x0: float,
    y0: float,
    n_tiles: int | None = None,
) -> list[Contour]:
    """Tile vertical edge pieces across gap_mm, centred."""
    if orn.height == 0:
        return []
    scale = width_mm / orn.height if orn.height > 0 else 1.0
    piece_h = orn.width * scale

    if piece_h > gap_mm:
        scale = gap_mm / orn.width
        piece_h = gap_mm
        width_mm = orn.height * scale

    n = n_tiles if n_tiles is not None else max(1, int(gap_mm / piece_h))
    # Scale piece to fit exactly n tiles across the gap
    piece_h = gap_mm / n
    width_mm = orn.height * (piece_h / orn.width)
    offset = 0.0

    contours = []
    for i in range(n):
        contours += _place_edge_v(orn, width_mm, piece_h,
                                  x0=x0, y0=y0 + offset + i * piece_h)
    return contours
