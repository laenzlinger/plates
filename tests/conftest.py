"""
conftest.py — shared pytest fixtures and helpers.
"""

import subprocess
from pathlib import Path

import pytest


def _find_font(name: str) -> str:
    """Find a font file by name using fc-match, falling back to a path search."""
    # Try fc-match first (works on Linux with fontconfig)
    try:
        result = subprocess.run(
            ["fc-match", "--format=%{file}", name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        path = result.stdout.strip()
        if path and Path(path).exists():
            return path
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # Common paths to search
    candidates = [
        f"/usr/share/fonts/TTF/{name}.ttf",
        f"/usr/share/fonts/truetype/roboto/{name}.ttf",
        f"/usr/share/fonts/truetype/{name}.ttf",
        f"/usr/share/fonts/{name}.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return c

    pytest.skip(f"Font '{name}' not found — install fonts-roboto or equivalent")


@pytest.fixture(scope="session")
def roboto_bold() -> str:
    """Path to Roboto-Bold.ttf, resolved for the current system."""
    return _find_font("Roboto-Bold")
