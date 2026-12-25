# plates

G-code and SVG generator for engraved and V-carved plates — labels, panels,
band name plates, instrument nameplates. Designed for wood and aluminium on
grbl/grblHAL/FluidNC machines.

## Features

- **Declarative YAML config** — describe a plate in a text file, get G-code and SVG out
- **Proper V-carving** — medial axis algorithm (via [pygeoops](https://github.com/pygeoops/pygeoops)) cuts along the stroke centreline with depth proportional to stroke width, same approach as F-Engrave
- **Ornamental frames** — corner and edge pieces from the [pgfornament vectorian](https://ctan.org/pkg/pgfornament) collection (196 ornaments, downloaded from CTAN on first use)
- **TTF/OTF fonts** — any installed font, composite glyphs (i, j, etc.) handled correctly
- **Material presets** — sensible feed/speed defaults for wood and aluminium
- **SVG preview** — check layout in a browser before cutting
- **grblHAL compatible** — validated output (line length, ASCII, feed rates)

## Quick start

```sh
mise install        # Python 3.13 + venv (requires mise)
make install        # install dependencies with uv
make generate       # generate G-code + SVG for all examples → out/
```

Or for a single config:

```sh
python3 plates.py examples/howlers.yaml --output-dir out
```

Open the preview before cutting:

```sh
firefox out/howlers.svg
```

## Config format

```yaml
plate:
  width: 180.0        # mm
  height: 80.0        # mm
  material: wood      # wood | alu

tool:
  vbit_angle: 60      # V-bit included angle (degrees)
  vbit_depth_max: 1.5 # max cut depth (mm)
  end_mill_dia: 3.0   # for pocket/profile cuts
  vcarve_densify: 0.5      # centreline accuracy (mm, -1 = auto)
  vcarve_min_branch: 2.0   # prune short ornament branches (mm, -1 = auto)

features:
  - type: frame
    corner: 33        # vectorian ornament number (see ornament/catalog.py)
    edge: 89
    margin: 2.0       # mm from plate edge

  - type: text
    text: "HOWLERS"
    x: 90.0           # center X (mm from left)
    y: 35.0           # center Y (mm from bottom)
    align: center     # left | center | right
    font: fonts/MyFont.ttf
    size: 16.0        # cap height in mm
    strategy: vcarve  # vcarve | pocket | outline

  - type: rect
    x: 5.0
    y: 5.0
    width: 90.0
    height: 40.0
    strategy: profile # profile | pocket | vcarve
    depth: 3.5

  - type: circle
    x: 30.0
    y: 20.0
    diameter: 8.5
    strategy: profile # profile | pocket | vcarve
    depth: 2.0

  - type: line
    x1: 5.0
    y1: 5.0
    x2: 95.0
    y2: 5.0
    strategy: vcarve
```

### Strategies

| Strategy  | Description |
|-----------|-------------|
| `vcarve`  | Medial axis V-carve — depth follows stroke width. Best for text and ornaments. |
| `outline` | Simple contour tracing at fixed depth. Faster, no pygeoops needed. |
| `pocket`  | Remove material inside the shape to a fixed depth. |
| `profile` | Cut around the outline of the shape (through cut). |

### Material defaults

|            | wood       | alu        |
|------------|-----------|-----------|
| Feed XY    | 800 mm/min | 150 mm/min |
| Feed Z     | 200 mm/min | 50 mm/min  |
| Depth/pass | 0.3 mm     | 0.1 mm     |
| Spindle    | 18000 RPM  | 10000 RPM  |

Override with a `feeds:` block:

```yaml
feeds:
  xy: 500
  z: 150
```

## Ornament frames

Ornament numbers refer to the [pgfornament vectorian](https://mirrors.ctan.org/graphics/pgf/contrib/pgfornament/doc/pgfornament-doc.pdf) collection.
Files are downloaded from CTAN on first use and cached in `~/.cache/plates/ornaments/`.

Recommended corner + edge combinations:

| Corner | Edge | Style |
|--------|------|-------|
| 61     | 88   | Classic Victorian (default) |
| 33     | 89   | Heavy acanthus + bold leaf |
| 34     | 87   | Ornate baroque + leaf |
| 6      | 46   | Simple floral + plain rule |
| 62     | 85   | Light Victorian + medium floral |

See `ornament/catalog.py` for the full list of curated corners and edges.

## Examples

| File | Description |
|------|-------------|
| `examples/label.yaml` | 80×30mm wood label with V-carved text and profile border |
| `examples/panel.yaml` | 120×40mm alu panel with labels and drilled holes |
| `examples/framed-label.yaml` | 120×60mm wood plate with Victorian frame |
| `examples/howlers.yaml` | 180×80mm band name plate with custom fonts and ornate frame |

## Project structure

```
plates.py               CLI entry point
config.py               YAML loading and validation
layout.py               TTF/OTF glyph extraction and text placement
preview.py              SVG preview generation
toolpath/
  common.py             G-code emitter, safe moves, helical entry
  vcarve.py             Simple contour-tracing V-carve (outline strategy)
  vcarve_medial.py      Medial axis V-carve via pygeoops
  pocket.py             Pocket and profile cuts via shapely
ornament/
  pgf.py                pgfornament .pgf file parser
  catalog.py            CTAN download/cache, ornament metadata
  frame.py              Corner + edge frame assembly
examples/               Example YAML configs
fonts/                  Fonts bundled with examples
tests/                  pytest test suite (153 tests)
```

## Dependencies

- [fonttools](https://github.com/fonttools/fonttools) — TTF/OTF glyph extraction
- [shapely](https://shapely.readthedocs.io) — 2D geometry, pocket toolpaths
- [pygeoops](https://github.com/pygeoops/pygeoops) — medial axis / centreline for V-carving
- [svgwrite](https://svgwrite.readthedocs.io) — SVG preview output
- [PyYAML](https://pyyaml.org) — config file parsing

## Development

```sh
make test    # run test suite
make lint    # ruff linter
make fmt     # ruff formatter
make cov     # test coverage report
make clean   # remove generated output
```

## License

MIT — see [LICENSE](LICENSE).
