#!/usr/bin/env python3
"""
plates.py — CLI entry point for the plates G-code and SVG generator.

Usage:
    python3 plates.py examples/label.yaml
    python3 plates.py examples/panel.yaml --output-dir ./out
    python3 plates.py examples/label.yaml --gcode-only
    python3 plates.py examples/label.yaml --preview-only
"""

import argparse
import sys
from pathlib import Path

import config as cfg
import preview as prev
from layout import resolve_text
from toolpath.common import GCode
from toolpath import pocket, vcarve, vcarve_medial
from config import (
    CircleFeature,
    FrameFeature,
    LineFeature,
    RectFeature,
    RoundedRectFeature,
    TextFeature,
)

def _vcarve_kwargs(tool: cfg.ToolConfig, feat=None) -> dict:
    densify = tool.vcarve_densify
    min_branch = tool.vcarve_min_branch
    if feat is not None and hasattr(feat, 'vcarve_densify') and feat.vcarve_densify is not None:
        densify = feat.vcarve_densify
    if feat is not None and hasattr(feat, 'vcarve_min_branch') and feat.vcarve_min_branch is not None:
        min_branch = feat.vcarve_min_branch
    return dict(densify_distance=densify, min_branch_length=min_branch)


def generate_gcode(conf: cfg.Config, layouts: dict, heightmap=None) -> str:
    """Generate G-code for all features in the config.

    Args:
        conf:      Loaded plate config.
        layouts:   Resolved text layouts keyed by feature index.
        heightmap: Optional HeightMap instance. When provided, a
                   HeightMapGCode emitter is used so all cutting moves
                   are transparently Z-compensated for surface variation.
    """
    if heightmap is not None:
        from toolpath.heightmap import HeightMapGCode
        gc = HeightMapGCode(conf.tool, heightmap)
    else:
        gc = GCode(conf.tool)
    plate_name = conf.source_path.stem if conf.source_path else "plate"
    gc.header(f"Plate: {plate_name}", conf.plate.material)

    for i, feat in enumerate(conf.features):
        label = f"feature[{i}]"
        kw = _vcarve_kwargs(conf.tool, feat)

        if isinstance(feat, cfg.TextFeature):
            layout = layouts.get(i)
            if layout is None:
                print(f"  WARNING: skipping text feature[{i}] '{feat.text}' (no layout)", file=sys.stderr)
                continue
            kw = _vcarve_kwargs(conf.tool, feat)
            if feat.strategy == "pocket_vcarve":
                pocket.pocket_vcarve_text(gc, layout, feat.depth, label=feat.text, **kw)
            elif feat.strategy == "vcarve":
                vcarve_medial.vcarve_medial_text(gc, layout, label=feat.text, **kw)
            elif feat.strategy == "outline":
                vcarve.vcarve_text(gc, layout, label=feat.text)
            else:
                pocket.pocket_text(gc, layout, feat.depth, label=feat.text)

        elif isinstance(feat, cfg.RectFeature):
            if feat.strategy == "vcarve":
                vcarve_medial.vcarve_medial_rect(gc, feat, label=label)
            elif feat.strategy == "profile":
                pocket.profile_rect(gc, feat, label=label)
            else:
                pocket.pocket_rect(gc, feat, label=label)

        elif isinstance(feat, cfg.CircleFeature):
            if feat.strategy == "vcarve":
                vcarve_medial.vcarve_medial_circle(gc, feat, label=label)
            elif feat.strategy == "profile":
                pocket.profile_circle(gc, feat, label=label)
            else:
                pocket.pocket_circle(gc, feat, label=label)

        elif isinstance(feat, cfg.LineFeature):
            if feat.strategy == "vcarve":
                vcarve_medial.vcarve_medial_line(gc, feat, label=label)
            else:
                vcarve.vcarve_line(gc, feat, label=label)

        elif isinstance(feat, cfg.RoundedRectFeature):
            vcarve.vcarve_rounded_rect(gc, feat, label=label)

        elif isinstance(feat, cfg.FrameFeature):
            from ornament.frame import FrameConfig, build_frame
            fc = FrameConfig(
                corner=feat.corner, edge=feat.edge,
                collection=feat.collection,
                edge_collection=feat.edge_collection,
                margin=feat.margin,
                corner_size=feat.corner_size, edge_thickness=feat.edge_thickness,
                tile=feat.tile, tile_h=feat.tile_h, tile_v=feat.tile_v,
                corner_raw=feat.corner_raw, edge_flip_y=feat.edge_flip_y,
                edge_scale=feat.edge_scale,
            )
            print(f"  Fetching ornaments {feat.corner} + {feat.edge} from CTAN (cached after first run)...")
            frame_contours = build_frame(conf.plate.width, conf.plate.height, fc)
            gc.comment(f"Frame: corner={feat.corner} edge={feat.edge} margin={feat.margin}mm")
            if feat.strategy == "vcarve":
                vcarve_medial.vcarve_medial_contours(gc, frame_contours, label=label, **kw)
            else:
                vcarve.vcarve_contours(gc, frame_contours, depth=conf.tool.vbit_depth_max, label=label)

    gc.footer()
    return gc.output()


def swap_xy_gcode(gcode: str, plate_width: float) -> str:
    """Rotate G-code 90° CCW: new_X = old_Y, new_Y = plate_width - old_X.

    Used when mounting the plate with long axis along machine Y.
    G53 machine-coordinate moves are not transformed.
    """
    import re

    result = []
    for line in gcode.splitlines():
        if line.startswith("(") or not line.strip() or "G53" in line:
            result.append(line)
            continue
        # Skip the final park move — it should stay at origin
        if line.strip() in ("G0 X0 Y0", "G0 Y0 X0"):
            result.append(line)
            continue

        # Extract all X and Y values from the line
        x_match = re.search(r"X([+-]?\d+\.?\d*)", line)
        y_match = re.search(r"Y([+-]?\d+\.?\d*)", line)

        if x_match or y_match:
            old_x = float(x_match.group(1)) if x_match else None
            old_y = float(y_match.group(1)) if y_match else None

            # Apply rotation: new_X = old_Y, new_Y = plate_width - old_X
            if old_x is not None and old_y is not None:
                new_x, new_y = old_y, plate_width - old_x
                line = re.sub(r"X[+-]?\d+\.?\d*", f"X{new_x:.3f}", line)
                line = re.sub(r"Y[+-]?\d+\.?\d*", f"Y{new_y:.3f}", line)
            elif old_x is not None:
                new_y = plate_width - old_x
                line = re.sub(r"X[+-]?\d+\.?\d*", f"Y{new_y:.3f}", line)
            elif old_y is not None:
                new_x = old_y
                line = re.sub(r"Y[+-]?\d+\.?\d*", f"X{new_x:.3f}", line)

        # Swap I/J arc offsets (rotation only, no mirror needed for offsets)
        if "I" in line or "J" in line:
            i_match = re.search(r"I([+-]?\d+\.?\d*)", line)
            j_match = re.search(r"J([+-]?\d+\.?\d*)", line)
            if i_match and j_match:
                old_i, old_j = float(i_match.group(1)), float(j_match.group(1))
                # 90° CCW: new_I = old_J, new_J = -old_I
                line = re.sub(r"I[+-]?\d+\.?\d*", f"I{old_j:.3f}", line)
                line = re.sub(r"J[+-]?\d+\.?\d*", f"J{-old_i:.3f}", line)

        result.append(line)
    return "\n".join(result)


def validate_gcode(gcode: str) -> list[str]:
    """Basic G-code validation (grblHAL compatible)."""
    errors = []
    for i, line in enumerate(gcode.splitlines(), 1):
        if line.startswith("("):
            # Comments may contain unicode (font names, symbols)
            if len(line) > 70:
                errors.append(f"  line {i}: comment too long ({len(line)} chars)")
            continue
        if not line.isascii():
            errors.append(f"  line {i}: non-ASCII: {repr(line)}")
        if len(line) > 70:
            errors.append(f"  line {i}: line too long ({len(line)} chars): {line[:50]}...")
    return errors


def main():
    p = argparse.ArgumentParser(
        description="Generate G-code and SVG preview for engraved plates"
    )
    p.add_argument("config", help="Path to plate YAML config file")
    p.add_argument("--output-dir", default=None,
                   help="Output directory (default: same as config file)")
    p.add_argument("--gcode-only", action="store_true",
                   help="Only generate G-code, skip SVG preview")
    p.add_argument("--preview-only", action="store_true",
                   help="Only generate SVG preview, skip G-code")
    p.add_argument("--stdout", action="store_true",
                   help="Print G-code to stdout instead of writing to file")
    p.add_argument("--heightmap", default=None, metavar="FILE",
                   help="JSON height map file for surface Z compensation. "
                        "Produced by engrave-setup.py. When supplied, all "
                        "cutting moves are offset by the interpolated surface "
                        "height at each XY position.")
    args = p.parse_args()

    # Load config
    print(f"Loading {args.config}...")
    conf = cfg.load(args.config)
    print(f"  Plate: {conf.plate.width}x{conf.plate.height}mm {conf.plate.material}")
    print(f"  Features: {len(conf.features)}")

    # Output directory
    config_path = Path(args.config)
    out_dir = Path(args.output_dir) if args.output_dir else config_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = config_path.stem

    # Resolve text layouts (needed for both gcode and preview)
    print("Resolving text layouts...")
    layouts = prev.resolve_layouts(conf)

    # Height map (optional)
    heightmap = None
    if args.heightmap:
        from toolpath.heightmap import HeightMap
        print(f"Loading height map {args.heightmap}...")
        heightmap = HeightMap.load(args.heightmap)
        print(f"  Grid: {heightmap.rows}×{heightmap.cols} points "
              f"({heightmap.x_min:.1f}..{heightmap.x_max:.1f} X, "
              f"{heightmap.y_min:.1f}..{heightmap.y_max:.1f} Y)")
        print(f"  Max deviation: {heightmap.max_deviation:.3f}mm  "
              f"Mean offset: {heightmap.mean_offset:.3f}mm")

    # G-code
    if not args.preview_only:
        print("Generating G-code...")
        gcode = generate_gcode(conf, layouts, heightmap=heightmap)
        if conf.plate.swap_xy:
            gcode = swap_xy_gcode(gcode, conf.plate.width)
            print("  X/Y rotated 90° CCW (long axis along machine Y)")
        errors = validate_gcode(gcode)
        if errors:
            print("G-code validation errors:", file=sys.stderr)
            for e in errors:
                print(e, file=sys.stderr)
            sys.exit(1)
        if args.stdout:
            print(gcode)
        else:
            gcode_path = out_dir / f"{stem}.nc"
            gcode_path.write_text(gcode)
            print(f"  Written: {gcode_path}")

    # SVG preview
    if not args.gcode_only:
        print("Generating SVG preview...")
        svg_path = out_dir / f"{stem}.svg"
        prev.generate(conf, layouts, svg_path)
        print(f"  Written: {svg_path}")

    print("Done.")


if __name__ == "__main__":
    main()
