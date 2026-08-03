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
    TextFeature,
)

def _vcarve_kwargs(tool: cfg.ToolConfig) -> dict:
    return dict(
        densify_distance=tool.vcarve_densify,
        min_branch_length=tool.vcarve_min_branch,
    )


def generate_gcode(conf: cfg.Config, layouts: dict) -> str:
    """Generate G-code for all features in the config."""
    gc = GCode(conf.tool)
    plate_name = conf.source_path.stem if conf.source_path else "plate"
    gc.header(f"Plate: {plate_name}", conf.plate.material)
    kw = _vcarve_kwargs(conf.tool)

    for i, feat in enumerate(conf.features):
        label = f"feature[{i}]"

        if isinstance(feat, cfg.TextFeature):
            layout = layouts.get(i)
            if layout is None:
                print(f"  WARNING: skipping text feature[{i}] '{feat.text}' (no layout)", file=sys.stderr)
                continue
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

        elif isinstance(feat, cfg.FrameFeature):
            from ornament.frame import FrameConfig, build_frame
            fc = FrameConfig(
                corner=feat.corner, edge=feat.edge, margin=feat.margin,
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


def swap_xy_gcode(gcode: str) -> str:
    """Swap X and Y coordinates in all G-code moves.

    Used when mounting the plate with long axis along machine Y.
    Transforms: X{val} → Y{val}, Y{val} → X{val}
    Also swaps I/J arc offsets.
    """
    import re
    result = []
    for line in gcode.splitlines():
        if line.startswith("(") or not line.strip() or "G53" in line:
            result.append(line)
            continue
        def swap(m):
            axis = m.group(1).upper()
            val = m.group(2)
            swapped = {"X": "Y", "Y": "X", "I": "J", "J": "I"}.get(axis, axis)
            return swapped + val
        line = re.sub(r"([XIJYxyij])([+-]?\d+\.?\d*)", swap, line)
        result.append(line)
    return "\n".join(result)


def validate_gcode(gcode: str) -> list[str]:
    """Basic G-code validation (grblHAL compatible)."""
    errors = []
    for i, line in enumerate(gcode.splitlines(), 1):
        if not line.isascii():
            errors.append(f"  line {i}: non-ASCII: {repr(line)}")
        if line.startswith("(") and len(line) > 70:
            errors.append(f"  line {i}: comment too long ({len(line)} chars)")
        if not line.startswith("(") and len(line) > 70:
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

    # G-code
    if not args.preview_only:
        print("Generating G-code...")
        gcode = generate_gcode(conf, layouts)
        if conf.plate.swap_xy:
            gcode = swap_xy_gcode(gcode)
            print("  X/Y swapped (long axis along machine Y)")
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
