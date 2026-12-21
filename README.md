# Cutefish Squircle App Icons

Generate a user-local application icon theme that gives app icons a consistent
squircle mask, sizing, soft shadow, and dark top-to-bottom color gradient. The
generator prefers Cutefish-native artwork and supports explicit custom icon
sources for apps that need different artwork.


![Launcher-style grid of normalized icons](docs/images/launcher-demo.png)

## Requirements

- Linux with the Cutefish icon theme installed
- Python 3.10 or newer
- Pillow, `rsvg-convert`, `gtk4-update-icon-cache`, and `gsettings`
- User-local application `.desktop` entries and/or top-level macOS `.app`
  bundles under `/Applications`

On Debian/Ubuntu, install the runtime tools with:

```bash
sudo apt install python3 python3-pil librsvg2-bin libgtk-4-bin libglib2.0-bin
```

## Install

Clone the repository and generate a preview:

```bash
git clone https://github.com/DebpratimSharma/cutefish-normalize-icons.git
cd cutefish-normalize-icons
./preview.sh
```

The comparison image is written to
`~/.local/share/icons/Cutefish-Squircle-preview/comparison.png`. To install and
activate the generated theme for your user:

```bash
./install.sh
```

Preview without installing:

```bash
./install.sh --preview
```

After adding apps or changing icon sources:

```bash
./update.sh
```

To restore the previous theme, patched app-bundle icons, and any configured
user-local desktop entries:

```bash
./uninstall.sh
```

By default, the generated theme is written to
`~/.local/share/icons/Cutefish-Squircle`; change `output_dir` in `config.json`
to select another location. Existing system-wide Linux icon themes and
desktop entries are not changed. The installer can update explicitly
configured `.desktop` files and redirects absolute-path icons only in
the user's applications directory (`$XDG_DATA_HOME/applications`, defaulting
to `~/.local/share/applications`), backs up their originals, and restores them
on uninstall. System desktop entries with absolute icon paths get a
user-local override rather than being edited in place. This allows
browser-installed PWAs and apps such as Dock Previews to use the generated
theme.

## Custom icon sources

The bundled KDE Connect artwork is selected by the `kdeconnect` entry in
`config.json`. Its GPL-3.0 license and attribution are in
[`icons/custom/`](icons/custom/README.md). To provide artwork for another app,
copy an icon you are permitted to use into `icons/custom/` and map its icon ID
to the relative file path:

```json
"custom_icons": {
  "kdeconnect": "icons/custom/kde-connect.svg",
  "antigravity": "icons/custom/antigravity.png"
}
```

The icon ID is normally the `Icon=` value in the app's desktop entry. If that
entry points directly to an absolute file path and must be changed to a themed
icon ID, configure the user-local desktop entry as well:

```json
"desktop_icon_overrides": {
  "antigravity.desktop": "antigravity",
  "my-editor.desktop": "my-editor"
}
```

Top-level macOS app bundles in `/Applications` are also discovered
automatically. Their `Contents/Info.plist` bundle ID and icon filename are
used to generate theme assets under the bundle ID, and the referenced ICNS is
normalized in place with compensation for Cutefish's ICNS scaling and clipping,
so Reef surfaces that read packaged artwork show the same outer mask as theme
icons. Original ICNS files are backed up under
`~/.local/share/cutefish-icons-mask/app-icons/` and restored on uninstall when
the app icon has not changed since normalization. An update may request
administrator authorization if an app bundle is not writable. Nested helper
bundles are ignored; app updates can replace their icon, so run `./update.sh`
again afterward. Cutefish caches bundle icon files in the running session, so
log out and back in after updating (or restoring) bundle icons to refresh icons
that were already loaded.
Configured custom icon sources are likewise generated under their mapping
keys, even when no matching `.desktop` entry is installed.

Only entries under `~/.local/share/applications` are patched. Their original
files are backed up under
`~/.local/share/cutefish-icons-mask/desktop-backups/`; uninstall restores them.
Remove an override if you do not want that desktop entry changed. Custom icon
paths are resolved relative to `config.json`. A missing configured asset is
reported and the normal source lookup is attempted instead.

Personal artwork under `icons/custom/local/` and `icons/custom/antigravity.*`
is ignored by Git. The Antigravity icon is proprietary and is deliberately not
included in this public project; obtain your own copy through the app and do
not redistribute it. The default configuration includes the ignored path
`icons/custom/antigravity.png` as an example; if it is absent, a warning is
logged and normal icon lookup continues.

## Source selection and rendering

Source lookup order is: configured custom artwork, the desktop entry's direct
icon path where supported, Cutefish, hicolor, Breeze, then pixmaps. Symbolic-only
artwork is excluded from app lookups; scalable artwork is preferred, and raster
artwork (including PNG, WebP, JPEG, BMP, GIF, ICO, and XPM) uses the largest
available variant. Desktop entries in nested application-menu folders are also
discovered. Near-full circular artwork is enlarged to cover the squircle tile
instead of being shrunk like a standalone glyph. The Cutefish date-aware Calendar
SVG is preserved so its live weekday and date remain visible. Both full-surface
icons and standalone marks use the same outer squircle tile dimensions.
The default `tile_inset` is zero, so that shared outer tile uses the full
normalized canvas.

With `"background": "sampled"`, the renderer samples two colors from the icon,
darkens them, and uses them in a vertical gradient. Whitish samples and bottom
colors too close to the top use the `#161806` fallback. Configuration options
for sizing, shadows, output directories, and fixed icon sizes are documented
inline in [`config.json`](config.json).

## Verify

Run the focused unit tests and validate the generated theme:

```bash
python3 -m unittest discover -s tests -v
python3 icon_normalizer.py --config config.json --validate
```

See [`TESTING.md`](TESTING.md) for what the automated checks cover.

## License

The project code is MIT-licensed; see [`LICENSE`](LICENSE). Icon artwork can
have separate licenses. The bundled KDE Connect source icon is GPL-3.0
licensed; its license and attribution are in [`icons/custom/`](icons/custom/README.md).
The demo images use Cutefish GPL-3.0 artwork, whose license is included in
[`docs/images/COPYING-Cutefish`](docs/images/COPYING-Cutefish). The Antigravity
icon is not redistributed here.
