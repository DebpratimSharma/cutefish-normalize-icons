# Testing

## Automated checks

Run the unit tests from the project root:

```bash
python3 -m unittest discover -s tests -v
```

The suite covers source selection (including custom icon overrides), desktop
icon-name overrides, gradient sampling and fallback colors, superellipse
masking with identical outer tile geometry, SVG rendering, and preservation of
the live-date Calendar SVG. It also checks near-full circular artwork fitting
and reversible user overrides for system desktop entries with absolute-path
icons.

Generate and validate the installed theme with:

```bash
python3 icon_normalizer.py --config config.json --validate
```

This validation checks the generated theme's required assets and image
dimensions. Installation and desktop integration should be tested in a
user session; no system-wide files are required.

## Demo assets

The images in `docs/images/` are generated comparisons, not desktop
screenshots. Their Cutefish artwork is GPL-3.0 licensed; license and source
credits are recorded alongside the images. Desktop integration and launcher
appearance depend on the desktop environment and installed icon theme.
