"""
Tests for ornament/pgf.py parser and ornament/frame.py placement.

Uses a small hand-crafted PGF string rather than downloading from CTAN,
so tests run offline.
"""

import pytest

from ornament import catalog
from ornament.frame import FrameConfig, build_frame
from ornament.pgf import parse, place

# === SAMPLE PGF CONTENT ===
# A minimal ornament: square with a diagonal, bounding box 0 0 100 100

SQUARE_PGF = """
\\r 0 0 100 100
\\i
\\m 0 0
\\l 100 0
\\l 100 100
\\l 0 100
\\o
\\m 0 0
\\l 100 100
\\o
\\s
"""

# Simple horizontal rule: 200 wide, 20 tall
RULE_PGF = """
\\r 0 0 200 20
\\i
\\m 0 10
\\l 200 10
\\o
\\s
"""

# Ornament with cubic beziers
BEZIER_PGF = """
\\r 0 0 50 50
\\i
\\m 0 0
\\c 10 30 40 30 50 0
\\o
\\s
"""


# === PGF PARSER ===


class TestPgfParser:
    def test_bounding_box(self):
        orn = parse(SQUARE_PGF)
        assert orn.x_min == 0.0
        assert orn.y_min == 0.0
        assert orn.x_max == 100.0
        assert orn.y_max == 100.0

    def test_width_height(self):
        orn = parse(SQUARE_PGF)
        assert orn.width == 100.0
        assert orn.height == 100.0

    def test_contour_count(self):
        orn = parse(SQUARE_PGF)
        assert len(orn.contours) == 2  # square + diagonal

    def test_move_segment(self):
        orn = parse(SQUARE_PGF)
        seg_type, pts = orn.contours[0][0]
        assert seg_type == "move"
        assert pts[0] == pytest.approx((0.0, 0.0))

    def test_line_segments(self):
        orn = parse(SQUARE_PGF)
        seg_type, pts = orn.contours[0][1]
        assert seg_type == "line"
        assert pts[0] == pytest.approx((100.0, 0.0))

    def test_close_segment(self):
        orn = parse(SQUARE_PGF)
        last_type, _ = orn.contours[0][-1]
        assert last_type == "close"

    def test_cubic_bezier_parsed(self):
        orn = parse(BEZIER_PGF)
        assert len(orn.contours) == 1
        seg_type, pts = orn.contours[0][1]
        assert seg_type == "curve"
        assert len(pts) == 3  # (c1x,c1y), (c2x,c2y), (x,y)
        assert pts[2] == pytest.approx((50.0, 0.0))

    def test_rule_dimensions(self):
        orn = parse(RULE_PGF)
        assert orn.width == pytest.approx(200.0)
        assert orn.height == pytest.approx(20.0)

    def test_non_zero_bbox_origin(self):
        """Ornaments with non-zero x_min/y_min parse correctly."""
        pgf = "\\r 10 5 110 55\n\\i\n\\m 10 5\n\\l 110 55\n\\o\n\\s"
        orn = parse(pgf)
        assert orn.x_min == 10.0
        assert orn.y_min == 5.0
        assert orn.width == 100.0
        assert orn.height == 50.0

    def test_empty_contour_not_added(self):
        """\\s without preceding \\m should not add empty contour."""
        orn = parse("\\r 0 0 10 10\n\\i\n\\s")
        assert orn.contours == []

    def test_negative_coordinates(self):
        pgf = "\\r -5 -5 5 5\n\\i\n\\m -5 -5\n\\l 5 5\n\\o\n\\s"
        orn = parse(pgf)
        _, pts = orn.contours[0][0]
        assert pts[0] == pytest.approx((-5.0, -5.0))

    def test_bare_bbox_no_backslash_r(self):
        """Some pgf files have bbox as '  0 0 205 205' with no \\r prefix."""
        pgf = " 0 0 205 205\n\\i\n\\m 0 0\n\\l 205 0\n\\o\n\\s"
        orn = parse(pgf)
        assert orn.width == pytest.approx(205.0)
        assert orn.height == pytest.approx(205.0)

    def test_no_bbox_falls_back_to_path_extents(self):
        """When no bbox line exists, compute from path coordinates."""
        pgf = "\\m 10 5\n\\l 80 5\n\\l 80 75\n\\l 10 75\n\\o\n\\s"
        orn = parse(pgf)
        assert orn.x_min == pytest.approx(10.0)
        assert orn.y_min == pytest.approx(5.0)
        assert orn.x_max == pytest.approx(80.0)
        assert orn.y_max == pytest.approx(75.0)

    def test_bbox_extended_to_path_extents(self):
        """Declared bbox smaller than actual paths — should expand to cover paths."""
        # Declared bbox 0 0 10 10, but path reaches (50, 50)
        pgf = "\\r 0 0 10 10\n\\i\n\\m 0 0\n\\l 50 0\n\\l 50 50\n\\l 0 50\n\\o\n\\s"
        orn = parse(pgf)
        assert orn.x_max == pytest.approx(50.0)
        assert orn.y_max == pytest.approx(50.0)


# === PLACE ===


class TestPlace:
    def test_scale_to_target_width(self):
        orn = parse(SQUARE_PGF)  # 100x100
        contours = place(orn, target_width_mm=10.0, target_height_mm=None, origin_x=0.0, origin_y=0.0)
        # First move should map (0,0) → (0,0)
        _, pts = contours[0][0]
        assert pts[0] == pytest.approx((0.0, 0.0))
        # First line endpoint (100,0) → (10,0)
        _, pts = contours[0][1]
        assert pts[0] == pytest.approx((10.0, 0.0))

    def test_scale_to_target_height(self):
        orn = parse(SQUARE_PGF)  # 100x100
        contours = place(orn, target_width_mm=10.0, target_height_mm=5.0, origin_x=0.0, origin_y=0.0)
        # (100,100) should map to (10, 5)
        # find the line to (100,100)
        _, pts = contours[0][3]  # 4th segment: line to (0,100)
        assert pts[0][1] == pytest.approx(5.0)

    def test_origin_translation(self):
        orn = parse(SQUARE_PGF)
        contours = place(orn, target_width_mm=10.0, target_height_mm=None, origin_x=5.0, origin_y=3.0)
        _, pts = contours[0][0]
        assert pts[0] == pytest.approx((5.0, 3.0))

    def test_flip_x(self):
        orn = parse(SQUARE_PGF)
        contours = place(orn, target_width_mm=10.0, target_height_mm=None, origin_x=0.0, origin_y=0.0, flip_x=True)
        # (0,0) flipped X at width=100 → (100,0) → scaled to (10,0)
        _, pts = contours[0][0]
        assert pts[0] == pytest.approx((10.0, 0.0))
        # (100,0) → (0,0) → scaled to (0,0)
        _, pts = contours[0][1]
        assert pts[0] == pytest.approx((0.0, 0.0))

    def test_flip_y(self):
        orn = parse(SQUARE_PGF)
        contours = place(orn, target_width_mm=10.0, target_height_mm=None, origin_x=0.0, origin_y=0.0, flip_y=True)
        # (0,0) flipped Y at height=100 → (0,100) → scaled to (0,10)
        _, pts = contours[0][0]
        assert pts[0] == pytest.approx((0.0, 10.0))

    def test_non_zero_bbox_offset(self):
        """Ornament with x_min=10 should still place at origin_x."""
        pgf = "\\r 10 0 110 100\n\\i\n\\m 10 0\n\\l 110 100\n\\o\n\\s"
        orn = parse(pgf)
        contours = place(orn, target_width_mm=10.0, target_height_mm=None, origin_x=5.0, origin_y=0.0)
        _, pts = contours[0][0]
        assert pts[0] == pytest.approx((5.0, 0.0))


# === FRAME BUILDER ===


def _square_orn(size=100):
    return parse(f"\\r 0 0 {size} {size}\n\\i\n\\m 0 0\n\\l {size} 0\n\\l {size} {size}\n\\l 0 {size}\n\\o\n\\s")


def _rule_orn(w=200, h=20):
    return parse(f"\\r 0 0 {w} {h}\n\\i\n\\m 0 {h // 2}\n\\l {w} {h // 2}\n\\o\n\\s")


class TestFrameBuilder:
    def _build(self, pw=120.0, ph=60.0, **kwargs):
        """Build a frame using mock ornaments injected via monkeypatch."""
        return pw, ph, kwargs

    def test_frame_produces_contours(self, monkeypatch):
        corner = _square_orn(100)
        edge = _rule_orn(200, 20)
        monkeypatch.setattr("ornament.catalog.get", lambda n, c="vectorian": corner if n == 61 else edge)

        cfg = FrameConfig(corner=61, edge=88, margin=2.0)
        contours = build_frame(120.0, 60.0, cfg)
        assert len(contours) > 0

    def test_frame_has_four_corners(self, monkeypatch):
        """Four corners = 4 x (contours per corner ornament)."""
        corner = _square_orn(100)
        edge = _rule_orn(200, 20)
        monkeypatch.setattr("ornament.catalog.get", lambda n, c="vectorian": corner if n == 61 else edge)

        # Each corner ornament has 1 contour (the square)
        cfg = FrameConfig(corner=61, edge=88, margin=2.0)
        contours = build_frame(120.0, 60.0, cfg)
        # At minimum 4 corner placements
        assert len(contours) >= 4

    def test_frame_corners_within_plate(self, monkeypatch):
        """All corner contour points must be inside plate bounds."""
        corner = _square_orn(100)
        edge = _rule_orn(200, 20)
        monkeypatch.setattr("ornament.catalog.get", lambda n, c="vectorian": corner if n == 61 else edge)

        pw, ph = 120.0, 80.0
        cfg = FrameConfig(corner=61, edge=88, margin=3.0, corner_size=15.0)
        contours = build_frame(pw, ph, cfg)

        from toolpath.vcarve import contour_to_polyline

        for contour in contours:
            for px, py in contour_to_polyline(contour):
                assert -0.1 <= px <= pw + 0.1, f"X={px} outside plate width {pw}"
                assert -0.1 <= py <= ph + 0.1, f"Y={py} outside plate height {ph}"

    def test_frame_explicit_corner_size(self, monkeypatch):
        corner = _square_orn(100)
        edge = _rule_orn(200, 20)
        monkeypatch.setattr("ornament.catalog.get", lambda n, c="vectorian": corner if n == 61 else edge)

        cfg = FrameConfig(corner=61, edge=88, margin=2.0, corner_size=10.0)
        # Should not raise
        contours = build_frame(100.0, 60.0, cfg)
        assert len(contours) > 0

    def test_frame_tile_mode(self, monkeypatch):
        corner = _square_orn(100)
        edge = _rule_orn(200, 20)
        monkeypatch.setattr("ornament.catalog.get", lambda n, c="vectorian": corner if n == 61 else edge)

        cfg = FrameConfig(corner=61, edge=88, margin=2.0, tile=True)
        contours = build_frame(200.0, 100.0, cfg)
        assert len(contours) > 0

    def test_frame_config_loaded_from_feature(self, monkeypatch):
        """FrameFeature parsed from YAML produces correct FrameConfig."""
        from config import _load_feature

        raw = {
            "type": "frame",
            "corner": 34,
            "edge": 87,
            "margin": 4.0,
            "corner_size": 12.0,
            "tile": True,
        }
        feat = _load_feature(raw)
        assert feat.corner == 34
        assert feat.edge == 87
        assert feat.margin == pytest.approx(4.0)
        assert feat.corner_size == pytest.approx(12.0)
        assert feat.tile is True

    def test_frame_defaults_from_feature(self):
        from config import _load_feature

        raw = {"type": "frame"}
        feat = _load_feature(raw)
        assert feat.corner == 61
        assert feat.edge == 88
        assert feat.margin == pytest.approx(3.0)
        assert feat.corner_size is None
        assert feat.tile is False


class TestCatalogFetch:
    def test_retries_when_a_mirror_fails(self, monkeypatch, tmp_path):
        calls = []

        def download(url, path):
            calls.append(url)
            if len(calls) < 3:
                raise OSError("bad mirror")
            path.write_text("pgf")

        monkeypatch.setattr("ornament.catalog.CACHE_DIR", tmp_path)
        monkeypatch.setattr("urllib.request.urlretrieve", download)
        assert catalog.fetch(61).read_text() == "pgf"
        assert len(calls) == 3

    def test_gives_up_after_all_attempts(self, monkeypatch, tmp_path):
        def download(url, path):
            path.write_text("partial")
            raise OSError("bad mirror")

        monkeypatch.setattr("ornament.catalog.CACHE_DIR", tmp_path)
        monkeypatch.setattr("urllib.request.urlretrieve", download)
        with pytest.raises(RuntimeError, match="bad mirror"):
            catalog.fetch(61)
        assert not list(tmp_path.iterdir())
