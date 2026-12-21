import io
import json
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_icon_patcher
import icon_normalizer as normalizer


class IconNormalizationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.config = normalizer.Config(
            theme_name="Test",
            output_resolution=128,
            superellipse_exponent=4.5,
            mask_supersampling=32,
            internal_padding=0.0,
            full_bleed_scale=1.02,
            glyph_scale=0.72,
            tile_inset=0.0,
            shadow_opacity=0.22,
            shadow_blur=0.012,
            shadow_offset_y=0.01,
            background="sampled",
            png_quality=95,
            launchpad_size=64,
            fixed_sizes=(16, 22, 32, 48, 64, 96, 128, 256),
            output_dir=root / "icons",
            base_theme="Cutefish",
            preview_dir=root / "preview",
            preview_limit=40,
            custom_icons={},
            desktop_icon_overrides={},
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_sampled_background_is_a_dark_vertical_gradient_from_icon_colors(self) -> None:
        source = Path(self.temp_dir.name) / "tile.png"
        image = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(image).rounded_rectangle(
            (8, 8, 120, 120), radius=24, fill=(40, 100, 200, 255)
        )
        ImageDraw.Draw(image).rectangle((24, 24, 104, 104), fill=(20, 200, 100, 255))
        image.save(source)

        self.assertTrue(normalizer.has_full_surface(image))
        top_color, bottom_color = normalizer.sampled_icon_colors(image)
        self.assertNotEqual(top_color, bottom_color)
        self.assertEqual(top_color, (20, 200, 100))
        self.assertEqual(bottom_color, (40, 100, 200))
        self.assertEqual(normalizer.darken_color(top_color), (10, 104, 52))
        self.assertEqual(normalizer.darken_color(bottom_color), (21, 52, 104))

        tile, _, _, _ = normalizer.normalize_layers(image, 128, self.config)
        self.assertEqual(tile.getpixel((0, 0))[:3], (10, 104, 52))
        self.assertEqual(tile.getpixel((0, tile.height - 1))[:3], (21, 52, 104))
        gradient = normalizer.background_layer(image, tile.width, self.config.background)
        middle = gradient.getpixel((0, gradient.height // 2))[:3]
        self.assertEqual(middle, (16, 78, 78))

        normalized = normalizer.normalize_icon(source, 128, self.config)
        self.assertEqual(normalized.getpixel((0, 0))[3], 0)
        self.assertGreater(normalized.getpixel((64, 2))[3], 0)
        self.assertEqual(normalized.getpixel((64, 64)), (20, 200, 100, 255))

    def test_whitish_gradient_stops_use_configured_dark_color(self) -> None:
        image = Image.new("RGBA", (128, 128), (250, 250, 250, 255))
        ImageDraw.Draw(image).rectangle((32, 32, 96, 96), fill=(255, 220, 220, 255))

        self.assertTrue(normalizer.is_whitish_color((250, 250, 250)))
        self.assertTrue(normalizer.is_whitish_color((255, 214, 201)))
        self.assertFalse(normalizer.is_whitish_color((40, 100, 200)))
        self.assertEqual(normalizer.gradient_color((250, 250, 250)), (22, 24, 6))
        self.assertEqual(normalizer.gradient_color((255, 214, 201)), (22, 24, 6))
        self.assertEqual(normalizer.gradient_color((40, 100, 200)), (40, 100, 200))

        colors = normalizer.sampled_icon_colors(image)
        gradient = normalizer.background_layer(image, 64, "sampled")
        endpoints = (gradient.getpixel((32, 0))[:3], gradient.getpixel((32, 63))[:3])
        self.assertEqual(
            endpoints,
            tuple(normalizer.darken_color(normalizer.gradient_color(color)) for color in colors),
        )
        self.assertEqual(endpoints, ((11, 12, 3), (11, 12, 3)))

    def test_nearby_bottom_gradient_color_uses_fallback(self) -> None:
        image = Image.new("RGBA", (128, 128), (200, 70, 30, 255))
        ImageDraw.Draw(image).rectangle((32, 32, 96, 96), fill=(220, 80, 40, 255))

        sampled = normalizer.sampled_icon_colors(image)
        self.assertLess(
            sum((a - b) ** 2 for a, b in zip(*sampled)),
            normalizer.NEAR_COLOR_DISTANCE**2,
        )
        top, bottom = normalizer.sampled_gradient_stops(image)
        self.assertEqual(top, normalizer.darken_color(sampled[0]))
        self.assertEqual(
            bottom,
            normalizer.darken_color(normalizer.GRADIENT_FALLBACK_COLOR),
        )

        gradient = normalizer.background_layer(image, 64, "sampled")
        self.assertEqual(gradient.getpixel((32, 0))[:3], top)
        self.assertEqual(gradient.getpixel((32, 63))[:3], bottom)

    def test_glyph_is_fitted_and_centered(self) -> None:
        source = Path(self.temp_dir.name) / "glyph.png"
        image = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.polygon(
            [(64, 8), (120, 64), (64, 120), (8, 64)],
            fill=(40, 100, 200, 255),
        )
        draw.ellipse((44, 44, 84, 84), fill=(255, 220, 0, 255))
        image.save(source)

        self.assertFalse(normalizer.has_full_surface(image))
        normalized = normalizer.normalize_icon(source, 128, self.config)
        yellow = normalized.convert("RGB").point(
            lambda value: 255 if value > 240 else 0
        ).getbbox()
        self.assertIsNotNone(yellow)
        assert yellow is not None
        self.assertLessEqual(abs((yellow[0] + yellow[2]) / 2 - 64), 1)
        self.assertLessEqual(abs((yellow[1] + yellow[3]) / 2 - 64), 1)
        self.assertLess(yellow[2] - yellow[0], 40)

    def test_standalone_artwork_uses_the_same_outer_mask_as_a_full_tile(self) -> None:
        root = Path(self.temp_dir.name)
        full_tile_path = root / "full-tile.png"
        glyph_path = root / "glyph.png"
        full_tile = Image.new("RGBA", (128, 128), (20, 100, 240, 255))
        glyph = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(glyph).polygon(
            [(64, 8), (120, 64), (64, 120), (8, 64)],
            fill=(20, 100, 240, 255),
        )
        full_tile.save(full_tile_path)
        glyph.save(glyph_path)

        _, _, full_mask, full_inset = normalizer.normalize_layers(
            normalizer.load_image(full_tile_path, 128), 128, self.config
        )
        _, _, glyph_mask, glyph_inset = normalizer.normalize_layers(
            normalizer.load_image(glyph_path, 128), 128, self.config
        )
        self.assertEqual(full_inset, 0)
        self.assertEqual(glyph_inset, 0)
        self.assertEqual(full_mask.getbbox(), (0, 0, 128, 128))
        self.assertEqual(full_mask.tobytes(), glyph_mask.tobytes())

    def test_squircle_mask_has_antialiased_edges_at_launcher_size(self) -> None:
        mask = normalizer.superellipse_mask(
            64, self.config.superellipse_exponent, self.config.mask_supersampling
        )
        partial_pixels = sum(0 < alpha < 255 for alpha in mask.getdata())
        self.assertGreaterEqual(partial_pixels, 300)

    def test_scalable_svg_uses_a_vector_clip_for_smooth_edges(self) -> None:
        source = Path(self.temp_dir.name) / "tile.png"
        image = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        ImageDraw.Draw(image).rounded_rectangle(
            (8, 8, 120, 120), radius=24, fill=(40, 100, 200, 255)
        )
        image.save(source)

        normalizer.write_theme(self.config, {"tile": source}, force=True)
        svg = self.config.output_dir / "apps/scalable/tile.svg"
        svg_content = svg.read_text(encoding="utf-8")
        self.assertIn("<clipPath", svg_content)
        self.assertGreaterEqual(svg_content.count(" L"), 2000)

        rendered_path = Path(self.temp_dir.name) / "rendered.svg.png"
        subprocess.run(
            ["rsvg-convert", "-w", "64", "-h", "64", "-o", str(rendered_path), str(svg)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        with Image.open(rendered_path) as rendered:
            alpha = rendered.convert("RGBA").getchannel("A")
            partial_pixels = sum(0 < value < 255 for value in alpha.getdata())
            self.assertEqual(alpha.getpixel((0, 0)), 0)
            self.assertGreater(partial_pixels, 200)

    def test_kdeconnect_uses_the_same_fit_mask_and_shadow_as_other_tiles(self) -> None:
        source = Path(self.temp_dir.name) / "preferences-kde-connect.png"
        image = Image.new("RGBA", (128, 128), (90, 130, 220, 255))
        image.save(source)

        normalized = normalizer.normalize_icon(source, 128, self.config)
        self.assertEqual(normalized.getpixel((0, 0))[3], 0)
        self.assertGreater(normalized.getpixel((64, 2))[3], 0)
        self.assertEqual(normalized.getpixel((64, 64))[:3], (90, 130, 220))

    def test_theme_lookup_ignores_symbolic_app_icon_when_full_icon_exists(self) -> None:
        theme = Path(self.temp_dir.name) / "hicolor"
        app_icon = theme / "scalable/apps/org.gnome.seahorse.Application.svg"
        symbolic_icon = theme / "symbolic/apps/org.gnome.seahorse.Application.svg"
        app_icon.parent.mkdir(parents=True)
        symbolic_icon.parent.mkdir(parents=True)
        app_icon.write_text("<svg/>", encoding="utf-8")
        symbolic_icon.write_text("<svg/>", encoding="utf-8")

        with patch.object(normalizer, "icon_data_dirs", return_value=[Path(self.temp_dir.name)]):
            selected = normalizer.resolve_icon("org.gnome.seahorse.Application")

        self.assertEqual(selected, app_icon.resolve())

    def test_theme_lookup_uses_largest_raster_variant(self) -> None:
        theme = Path(self.temp_dir.name) / "hicolor"
        paths = [
            theme / "16x16/apps/brave-browser.png",
            theme / "256x256/apps/brave-browser.png",
        ]
        for size, path in zip((16, 256), paths):
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGBA", (size, size), (255, 80, 0, 255)).save(path)

        with patch.object(normalizer, "icon_data_dirs", return_value=[Path(self.temp_dir.name)]):
            selected = normalizer.resolve_icon("brave-browser")

        self.assertEqual(selected, paths[-1].resolve())

    def test_custom_icon_override_precedes_theme_lookup_and_resolves_relative_to_config(self) -> None:
        root = Path(self.temp_dir.name)
        custom_icon = root / "icons/custom/custom-app.png"
        custom_icon.parent.mkdir(parents=True)
        Image.new("RGBA", (32, 32), (0, 100, 200, 255)).save(custom_icon)
        config_path = root / "config.json"
        config_path.write_text(
            '{"theme_name":"Test","output_resolution":128,'
            '"superellipse_exponent":4.5,"mask_supersampling":32,'
            '"internal_padding":0,"full_bleed_scale":1.02,"glyph_scale":0.72,'
            '"tile_inset":0,"shadow_opacity":0.22,"shadow_blur":0.012,'
            '"shadow_offset_y":0.01,"background":"sampled","png_quality":95,'
            '"launchpad_size":64,"fixed_sizes":[16,22,32,48,64,96,128,256],'
            '"output_dir":"~/icons/Test","base_theme":"Cutefish",'
            '"preview_dir":"~/icons/Test-preview","preview_limit":40,'
            '"custom_icons":{"custom-app":"icons/custom/custom-app.png"}}',
            encoding="utf-8",
        )

        config = normalizer.Config.load(config_path)
        self.assertEqual(config.custom_icons["custom-app"], custom_icon.resolve())
        self.assertEqual(
            normalizer.resolve_icon("custom-app", config.custom_icons),
            custom_icon.resolve(),
        )

    def test_kdeconnect_custom_icon_alias_is_used(self) -> None:
        custom_icon = Path(self.temp_dir.name) / "kde-connect.svg"
        custom_icon.write_text("<svg/>", encoding="utf-8")
        selected = normalizer.resolve_icon(
            "org.kde.kdeconnect-app", {"kdeconnect": custom_icon}
        )
        self.assertEqual(selected, custom_icon.resolve())

    def test_custom_icon_is_generated_without_desktop_entry(self) -> None:
        custom_icon = Path(self.temp_dir.name) / "custom-iina.png"
        custom_icon.write_bytes(b"custom icon source")

        with (
            patch.object(normalizer, "desktop_dirs", return_value=[]),
            patch.object(normalizer, "discover_macos_app_icons", return_value={}),
        ):
            icons = normalizer.discover_desktop_icons(
                {"com.colliderli.iina": custom_icon},
                {},
            )

        self.assertEqual(
            icons["com.colliderli.iina"],
            custom_icon.resolve(),
        )

    def test_macos_app_bundle_icon_is_discovered_by_bundle_id(self) -> None:
        applications_dir = Path(self.temp_dir.name) / "Applications"
        app_bundle = applications_dir / "IINA.app"
        resources = app_bundle / "Contents/Resources"
        resources.mkdir(parents=True)
        with (app_bundle / "Contents/Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleIdentifier": "com.colliderli.iina",
                    "CFBundleIconFile": "iina",
                },
                stream,
            )
        nested_bundle = app_bundle / "Contents/Frameworks/Helper.app"
        nested_bundle_contents = nested_bundle / "Contents"
        nested_bundle_contents.mkdir(parents=True)
        with (nested_bundle_contents / "Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleIdentifier": "com.colliderli.iina.helper",
                    "CFBundleIconFile": "helper",
                },
                stream,
            )
        icon_path = resources / "iina.icns"
        Image.new("RGBA", (32, 32), (20, 40, 60, 255)).save(
            icon_path, format="PNG"
        )

        icons = normalizer.discover_macos_app_icons(applications_dir)

        self.assertEqual(icons, {"com.colliderli.iina": icon_path.resolve()})

    def test_desktop_discovery_includes_macos_app_icons(self) -> None:
        source = Path(self.temp_dir.name) / "iina.icns"
        source.write_bytes(b"app bundle icon")
        macos_icons = {"com.colliderli.iina": source}

        with (
            patch.object(normalizer, "desktop_dirs", return_value=[]),
            patch.object(
                normalizer,
                "discover_macos_app_icons",
                return_value=macos_icons,
            ),
        ):
            icons = normalizer.discover_desktop_icons()

        self.assertEqual(icons["com.colliderli.iina"], source)

    def test_app_icns_is_normalized_idempotently_and_restored(self) -> None:
        root = Path(self.temp_dir.name)
        applications_dir = root / "Applications"
        app_bundle = applications_dir / "IINA.app"
        resources = app_bundle / "Contents/Resources"
        resources.mkdir(parents=True)
        with (app_bundle / "Contents/Info.plist").open("wb") as stream:
            plistlib.dump(
                {
                    "CFBundleIdentifier": "com.colliderli.iina",
                    "CFBundleName": "IINA",
                    "CFBundleIconFile": "iina",
                },
                stream,
            )

        source_image = Image.new("RGBA", (256, 256), (30, 90, 180, 255))
        png_buffer = io.BytesIO()
        source_image.save(png_buffer, format="PNG")
        png_data = png_buffer.getvalue()
        chunk = b"ic08" + (len(png_data) + 8).to_bytes(4, "big") + png_data
        original_icns = b"icns" + (len(chunk) + 8).to_bytes(4, "big") + chunk
        target = resources / "iina.icns"
        target.write_bytes(original_icns)
        backup_dir = root / "data/cutefish-icons-mask/app-icons"

        with self.assertLogs("cutefish-app-icon-patcher", level="INFO") as logs:
            app_icon_patcher.apply_patches(
                applications_dir, backup_dir, self.config
            )
        self.assertIn("Log out and back in", "\n".join(logs.output))
        patched = target.read_bytes()
        backup = next(backup_dir.glob("*.icns"))
        self.assertEqual(backup.read_bytes(), original_icns)
        with Image.open(io.BytesIO(patched)) as normalized:
            self.assertEqual(normalized.format, "ICNS")
            self.assertEqual(normalized.size, (1024, 1024))
            self.assertEqual(normalized.getchannel("A").getpixel((0, 0)), 0)

        with patch.object(normalizer, "expand", return_value=root / "data"):
            self.assertEqual(
                normalizer.original_macos_icon_path(target.resolve()),
                backup,
            )
            app_icon_patcher.apply_patches(
                applications_dir, backup_dir, self.config
            )
            self.assertEqual(target.read_bytes(), patched)
            with self.assertLogs("cutefish-app-icon-patcher", level="INFO") as logs:
                app_icon_patcher.restore_patches(applications_dir, backup_dir)
            self.assertIn("Log out and back in", "\n".join(logs.output))

        self.assertEqual(target.read_bytes(), original_icns)
        self.assertFalse(backup_dir.exists())

    def test_app_icns_compensates_for_cutefish_renderer_scale(self) -> None:
        source_image = Image.new("RGBA", (256, 256), (30, 90, 180, 255))
        contents = app_icon_patcher.image_to_icns(source_image, self.config)

        position = 8
        ic08: Image.Image | None = None
        while position < len(contents):
            chunk_type = contents[position : position + 4]
            chunk_length = int.from_bytes(contents[position + 4 : position + 8], "big")
            if chunk_type == b"ic08":
                with Image.open(
                    io.BytesIO(contents[position + 8 : position + chunk_length])
                ) as chunk_image:
                    ic08 = chunk_image.convert("RGBA")
                break
            position += chunk_length
        if ic08 is None:
            self.fail("Generated ICNS is missing its 256px chunk")

        rendered_size = 128
        extent = rendered_size * app_icon_patcher.CUTEEFISH_ICNS_SCALE
        render_scale = ic08.width / extent
        offset = (extent - rendered_size) * render_scale / 2
        rendered = ic08.transform(
            (rendered_size, rendered_size),
            Image.Transform.AFFINE,
            (render_scale, 0, offset, 0, render_scale, offset),
            Image.Resampling.BICUBIC,
            fillcolor=(0, 0, 0, 0),
        )
        expected = normalizer.normalize_image(
            source_image, rendered_size, self.config
        )
        alpha_differences = [
            abs(
                rendered.getpixel((x, y))[3]
                - expected.getpixel((x, y))[3]
            )
            for y in range(rendered_size)
            for x in range(rendered_size)
        ]
        self.assertLess(sum(alpha_differences) / len(alpha_differences), 2)

    def test_desktop_icon_override_selects_custom_source_and_theme_name(self) -> None:
        root = Path(self.temp_dir.name)
        desktop_dir = root / "applications"
        desktop_dir.mkdir()
        custom_icon = root / "icons/custom/editor.svg"
        custom_icon.parent.mkdir(parents=True)
        custom_icon.write_text("<svg/>", encoding="utf-8")
        (desktop_dir / "my-editor.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Editor\nIcon=/missing/editor.png\n",
            encoding="utf-8",
        )

        with patch.object(normalizer, "desktop_dirs", return_value=[desktop_dir]):
            icons = normalizer.discover_desktop_icons(
                {"custom-editor": custom_icon},
                {"my-editor.desktop": "custom-editor"},
            )

        self.assertEqual(icons["custom-editor"], custom_icon.resolve())
        self.assertEqual(icons["my-editor"], custom_icon.resolve())

    def test_pwa_absolute_icon_is_generated_and_desktop_entry_is_rewritten(self) -> None:
        root = Path(self.temp_dir.name)
        data_home = root / "data"
        desktop_dir = data_home / "applications"
        (desktop_dir / "browser").mkdir(parents=True)
        source = data_home / "icons/hicolor/128x128/apps/chrome-pwa-id.png"
        source.parent.mkdir(parents=True)
        Image.new("RGBA", (128, 128), (30, 90, 180, 255)).save(source)
        desktop = desktop_dir / "browser/chrome-pwa-id-Default.desktop"
        original = (
            "[Desktop Entry]\nType=Application\nName=Web App\n"
            f"Icon={source}\nExec=browser --app-id=pwa-id\n"
        )
        desktop.write_text(original, encoding="utf-8")
        backup_dir = root / "backups"

        with patch.object(normalizer, "desktop_dirs", return_value=[desktop_dir]):
            icons = normalizer.discover_desktop_icons()
        self.assertEqual(icons["chrome-pwa-id-Default"], source.resolve())
        normalizer.write_theme(self.config, icons, force=True)
        self.assertTrue(
            (self.config.output_dir / "apps/scalable/chrome-pwa-id-Default.svg").is_file()
        )

        with patch.object(normalizer, "desktop_dirs", return_value=[desktop_dir]):
            changed = normalizer.patch_user_desktop_entries(
                {}, data_home=data_home, backup_dir=backup_dir
            )

        self.assertEqual(changed, 1)
        self.assertIn("Icon=chrome-pwa-id-Default\n", desktop.read_text(encoding="utf-8"))
        self.assertEqual(
            (backup_dir / "browser" / desktop.name).read_text(encoding="utf-8"),
            original,
        )

    def test_system_desktop_absolute_icon_gets_reversible_user_override(self) -> None:
        root = Path(self.temp_dir.name)
        data_home = root / "data"
        user_apps = data_home / "applications"
        user_apps.mkdir(parents=True)
        system_apps = root / "system-applications"
        system_apps.mkdir()
        icon = root / "icons/cute-preview.svg"
        icon.parent.mkdir()
        icon.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
            '<rect width="64" height="64" fill="#2878ff"/></svg>',
            encoding="utf-8",
        )
        desktop = system_apps / "cute-preview.desktop"
        original = (
            "[Desktop Entry]\nType=Application\nName=Dock Previews\n"
            f"Icon={icon}\nExec=cute-preview\n"
        )
        desktop.write_text(original, encoding="utf-8")
        backup_dir = root / "desktop-backups"

        with patch.object(
            normalizer, "desktop_dirs", return_value=[user_apps, system_apps]
        ):
            icons = normalizer.discover_desktop_icons()
            self.assertEqual(icons["cute-preview"], icon.resolve())
            with patch.object(normalizer.shutil, "which", return_value=None):
                changed = normalizer.patch_user_desktop_entries(
                    {}, data_home=data_home, backup_dir=backup_dir
                )
                repeated = normalizer.patch_user_desktop_entries(
                    {}, data_home=data_home, backup_dir=backup_dir
                )

        override = user_apps / desktop.name
        self.assertEqual(changed, 1)
        self.assertEqual(repeated, 0)
        self.assertIn("Icon=cute-preview\n", override.read_text(encoding="utf-8"))
        self.assertEqual((backup_dir / desktop.name).read_text(encoding="utf-8"), original)
        marker = backup_dir / f"{desktop.name}.generated"
        self.assertEqual(marker.read_text(encoding="ascii"), normalizer.file_hash(override))

    def test_near_full_circle_is_enlarged_to_cover_mask_corners(self) -> None:
        source = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        ImageDraw.Draw(source).ellipse((2, 2, 254, 254), fill=(255, 255, 255, 255))

        self.assertTrue(normalizer.is_near_full_circle(source))
        normalized = normalizer.normalize_image(source, 128, self.config)

        for point in ((12, 12), (115, 12), (12, 115), (115, 115)):
            self.assertEqual(normalized.getpixel(point)[:3], (255, 255, 255))

    def test_nested_desktop_entries_and_webp_theme_icons_are_discovered(self) -> None:
        root = Path(self.temp_dir.name)
        desktop_dir = root / "applications"
        nested_desktop = desktop_dir / "browser/pwa.desktop"
        nested_desktop.parent.mkdir(parents=True)
        nested_desktop.write_text(
            "[Desktop Entry]\nType=Application\nName=Nested Web App\nIcon=nested-webp\n",
            encoding="utf-8",
        )
        icon_root = root / "icons/hicolor"
        webp_icon = icon_root / "128x128/apps/nested-webp.webp"
        webp_icon.parent.mkdir(parents=True)
        Image.new("RGBA", (128, 128), (30, 90, 180, 255)).save(webp_icon, format="WEBP")

        with (
            patch.object(normalizer, "desktop_dirs", return_value=[desktop_dir]),
            patch.object(normalizer, "icon_data_dirs", return_value=[root / "icons"]),
        ):
            icons = normalizer.discover_desktop_icons()

        self.assertEqual(icons["browser-pwa"], webp_icon.resolve())

    def test_theme_icon_lookup_skips_unreadable_xpm(self) -> None:
        theme_root = Path(self.temp_dir.name) / "icons/Cutefish"
        apps_dir = theme_root / "apps/64"
        apps_dir.mkdir(parents=True)
        (apps_dir / "broken-icon.xpm").write_text(
            '/* XPM */\nstatic char *broken[] = {\n"1 1 257 1",\n};\n',
            encoding="utf-8",
        )
        valid_icon = apps_dir / "broken-icon.png"
        Image.new("RGBA", (64, 64), (20, 40, 60, 255)).save(valid_icon)

        with self.assertNoLogs(normalizer.LOG, level="WARNING"):
            selected = normalizer.find_theme_icon(
                theme_root, "broken-icon", (".svg", ".png", ".xpm")
            )

        self.assertEqual(selected, valid_icon.resolve())

    def test_theme_generation_preserves_dated_calendar_svg_slots(self) -> None:
        root = Path(self.temp_dir.name)
        icon_root = root / "icons/Cutefish"
        apps_dir = icon_root / "apps"
        desktop_dir = root / "applications"
        regular_icon = apps_dir / "scalable/calendar.svg"
        dated_icon = apps_dir / "scalable@dated/calendar.svg"
        regular_icon.parent.mkdir(parents=True)
        dated_icon.parent.mkdir(parents=True)
        desktop_dir.mkdir()
        (desktop_dir / "cutefish-calendar.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=Calendar\nIcon=office-calendar\n",
            encoding="utf-8",
        )
        regular_icon.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
            '<rect x="4" y="4" width="56" height="56" rx="14" fill="#ffffff"/>'
            "</svg>",
            encoding="utf-8",
        )
        dated_contents = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" '
            'viewBox="0 0 64 64">'
            '<rect id="weekday" x="12" y="14" width="40" height="8"/>'
            '<rect id="day" x="10" y="31" width="44" height="19"/>'
            '<rect id="day-alone" x="8" y="19" width="48" height="26"/>'
            "</svg>"
        )
        dated_icon.write_text(dated_contents, encoding="utf-8")

        with (
            patch.object(normalizer, "desktop_dirs", return_value=[desktop_dir]),
            patch.object(normalizer, "icon_data_dirs", return_value=[root / "icons"]),
        ):
            icons = normalizer.discover_desktop_icons()
        self.assertIn("calendar", icons)

        normalizer.write_theme(self.config, icons, force=True)

        output = self.config.output_dir / "apps/scalable@dated"
        dated_output = output / "office-calendar.svg"
        dated_root = ElementTree.parse(dated_output).getroot()
        self.assertEqual(
            {element.get("id") for element in dated_root.iter()}
            & {"weekday", "day", "day-alone"},
            {"weekday", "day", "day-alone"},
        )
        view_box = tuple(float(value) for value in dated_root.get("viewBox", "").split())
        self.assertAlmostEqual(
            56 / view_box[2], 1 - 2 * self.config.tile_inset, places=5
        )
        namespace = {"svg": "http://www.w3.org/2000/svg"}
        dated_group = dated_root.find("svg:g", namespace)
        self.assertIsNotNone(dated_group)
        clip_reference = dated_group.get("clip-path", "")
        self.assertTrue(clip_reference.startswith("url(#"))
        self.assertTrue(clip_reference.endswith(")"))
        clip_id = clip_reference[len("url(#") : -1]
        dated_clip = dated_root.find(
            f".//svg:clipPath[@id='{clip_id}']/svg:path", namespace
        )
        self.assertIsNotNone(dated_clip)
        self.assertEqual(
            dated_clip.get("d"),
            normalizer.superellipse_svg_path(
                view_box[2],
                view_box[2] * self.config.tile_inset,
                self.config.superellipse_exponent,
                view_box[0],
                view_box[1],
            ),
        )
        self.assertEqual(
            dated_output.read_bytes(), (output / "calendar.svg").read_bytes()
        )
        self.assertTrue(
            (self.config.output_dir / "apps/scalable/calendar.svg").is_file()
        )
        self.assertFalse(
            (self.config.output_dir / "apps/128/calendar.png").exists()
        )
        theme_index = (self.config.output_dir / "index.theme").read_text(encoding="utf-8")
        self.assertNotIn("apps/scalable@dated", theme_index)

    def test_skipped_icon_refreshes_manifest_source_path(self) -> None:
        root = Path(self.temp_dir.name)
        first_source = root / "first.png"
        second_source = root / "second.png"
        image = Image.new("RGBA", (32, 32), (20, 40, 60, 255))
        image.save(first_source)
        image.save(second_source)

        normalizer.write_theme(self.config, {"sample": first_source}, force=True)
        manifest = normalizer.write_theme(self.config, {"sample": second_source})

        self.assertEqual(manifest["skipped"], ["sample"])
        stored_manifest = (self.config.output_dir / "generation.json").read_text(
            encoding="utf-8"
        )
        self.assertEqual(
            json.loads(stored_manifest)["icons"]["sample"]["source"],
            str(second_source),
        )


if __name__ == "__main__":
    unittest.main()
