"""
ornament/catalog.py — Download and cache pgfornament PGF files.

Supports two collections:
  vectorian  — 196 Western/Victorian ornaments (default)
  han        — 78 Chinese/East Asian ornaments

Files are downloaded from CTAN on first use and cached in
~/.cache/plates/ornaments/. No internet required after first run.
"""

from __future__ import annotations

import urllib.request
from pathlib import Path

from ornament.pgf import PgfOrnament, parse_file

# Layout and file names as of pgfornament 1.4
CTAN_BASE = "https://mirrors.ctan.org/graphics/pgf/contrib/pgfornament/generic"
# CTAN redirects every request to a random mirror, and some mirrors are broken
DOWNLOAD_ATTEMPTS = 5
CACHE_DIR = Path.home() / ".cache" / "plates" / "ornaments"

# === ORNAMENT METADATA ===

CORNERS = {
    6: "simple floral corner",
    14: "leaf spray corner",
    31: "simple acanthus corner",
    32: "medium acanthus corner",
    33: "full acanthus corner",
    34: "ornate baroque corner",
    35: "flowing floral corner",
    36: "thistle corner",
    38: "ribbon corner",
    49: "bracket corner",
    52: "curled bracket corner",
    61: "classic Victorian corner (most popular)",
    62: "lighter Victorian corner",
    63: "leaf corner",
    64: "simple leaf corner",
}

EDGES = {
    46: "simple straight rule",
    47: "dotted rule",
    48: "ornate rule",
    69: "floral centre rule",
    71: "wavy rule",
    72: "beaded rule",
    73: "double rule",
    74: "triple rule",
    75: "rope rule",
    76: "chain rule",
    82: "simple floral edge",
    85: "medium floral edge",
    86: "dense floral edge",
    87: "leaf edge (most popular)",
    88: "fine leaf edge",
    89: "bold leaf edge",
}

DEFAULT_CORNER = 61
DEFAULT_EDGE = 88


def cache_path(num: int, collection: str = "vectorian") -> Path:
    if collection == "han":
        return CACHE_DIR / f"pgfhan{num}.pgf"
    return CACHE_DIR / f"vectorian{num}.pgf"


def fetch(num: int, collection: str = "vectorian") -> Path:
    """Return local path to ornament PGF file, downloading if needed."""
    path = cache_path(num, collection)
    if path.exists():
        return path

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    family = "pgfhan" if collection == "han" else "vectorian"
    url = f"{CTAN_BASE}/{family}/pgfornament-{family}{num}.pgf"
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            urllib.request.urlretrieve(url, path)
            break
        except Exception as e:
            path.unlink(missing_ok=True)  # no half-written file in the cache
            if attempt < DOWNLOAD_ATTEMPTS:
                continue
            raise RuntimeError(
                f"Could not download ornament {collection}/{num} from CTAN: {e}\n"
                f"URL: {url}\n"
                f"Check your internet connection or manually place the file at:\n"
                f"  {path}"
            )
    return path


def get(num: int, collection: str = "vectorian") -> PgfOrnament:
    """Return parsed PgfOrnament for the given ornament number and collection."""
    return parse_file(fetch(num, collection))


def prefetch(corner: int, edge: int, collection: str = "vectorian"):
    """Pre-download both ornaments needed for a frame."""
    fetch(corner, collection)
    fetch(edge, collection)
