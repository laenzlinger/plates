"""
ornament/catalog.py — Download and cache pgfornament vectorian PGF files.

Files are downloaded from CTAN on first use and cached in
~/.cache/plates/ornaments/. No internet required after first run.

Also provides metadata: which ornaments work well as corners vs edges,
and their natural orientation (corner = bottom-left by convention).

Corner convention in pgfornament:
  The raw file is the bottom-left corner.
  Rotations produce the other three:
    bottom-right: flip_x=True
    top-left:     flip_y=True
    top-right:    flip_x=True, flip_y=True

Edge convention:
  Horizontal edge (bottom/top): raw file, stretched in X.
  Vertical edge (left/right): rotate 90° CCW.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from ornament.pgf import PgfOrnament, parse_file

CTAN_BASE = "https://mirrors.ctan.org/macros/latex/contrib/tkz/pgfornament/generic/vectorian"
CACHE_DIR = Path.home() / ".cache" / "plates" / "ornaments"

# === ORNAMENT METADATA ===
# Curated list of ornaments suitable for frames.
# aspect: approximate w/h ratio of the raw file (for UI hints).
# These are all from the vectorian set (1–196).

CORNERS = {
    # num: description
    6:   "simple floral corner",
    14:  "leaf spray corner",
    31:  "simple acanthus corner",
    32:  "medium acanthus corner",
    33:  "full acanthus corner",
    34:  "ornate baroque corner",
    35:  "flowing floral corner",
    36:  "thistle corner",
    38:  "ribbon corner",
    49:  "bracket corner",
    52:  "curled bracket corner",
    61:  "classic Victorian corner (most popular)",
    62:  "lighter Victorian corner",
    63:  "leaf corner",
    64:  "simple leaf corner",
}

EDGES = {
    # num: description
    46:  "simple straight rule",
    47:  "dotted rule",
    48:  "ornate rule",
    69:  "floral centre rule",
    71:  "wavy rule",
    72:  "beaded rule",
    73:  "double rule",
    74:  "triple rule",
    75:  "rope rule",
    76:  "chain rule",
    82:  "simple floral edge",
    85:  "medium floral edge",
    86:  "dense floral edge",
    87:  "leaf edge (most popular)",
    88:  "fine leaf edge",
    89:  "bold leaf edge",
}

# Default frame style: corner 61 + edge 88 (classic Victorian look)
DEFAULT_CORNER = 61
DEFAULT_EDGE = 88


def cache_path(num: int) -> Path:
    return CACHE_DIR / f"vectorian{num}.pgf"


def fetch(num: int) -> Path:
    """Return local path to ornament PGF file, downloading if needed."""
    path = cache_path(num)
    if path.exists():
        return path

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    url = f"{CTAN_BASE}/vectorian{num}.pgf"
    try:
        urllib.request.urlretrieve(url, path)
    except Exception as e:
        raise RuntimeError(
            f"Could not download ornament {num} from CTAN: {e}\n"
            f"URL: {url}\n"
            f"Check your internet connection or manually place the file at:\n"
            f"  {path}"
        )
    return path


def get(num: int) -> PgfOrnament:
    """Return parsed PgfOrnament for the given vectorian number."""
    return parse_file(fetch(num))


def prefetch(corner: int, edge: int):
    """Pre-download both ornaments needed for a frame."""
    fetch(corner)
    fetch(edge)
