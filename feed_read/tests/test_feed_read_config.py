"""Tests for shared media_feeds TOML config loading, writing, and permissions."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import feed_read

_POSIX_ONLY_REASON = "needs POSIX symlinks and file modes, which Windows lacks"
posix_filesystem_only = unittest.skipIf(sys.platform == "win32", _POSIX_ONLY_REASON)


class FeedConfigTest(unittest.TestCase):
    def test_default_config_path_under_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            with mock.patch.object(Path, "home", return_value=fake_home):
                expected = fake_home / ".config" / "media_feeds" / "config.toml"
                self.assertEqual(feed_read.default_config_path(), expected)

    def test_missing_default_config_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.toml"
            cfg = feed_read.load_config(missing, explicit=False)
            self.assertEqual(cfg, feed_read.MediaFeedsConfig())

    def test_missing_explicit_config_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope.toml"
            with self.assertRaises(feed_read.ConfigError):
                feed_read.load_config(missing, explicit=True)

    def test_invalid_toml_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "config.toml"
            bad.write_text(
                "[film_scan\nusername = 'x'\n", encoding="utf-8", newline="\n"
            )
            with self.assertRaises(feed_read.ConfigError):
                feed_read.load_config(bad, explicit=True)

    def test_unreadable_path_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "as_dir"
            directory.mkdir()
            with self.assertRaises(feed_read.ConfigError):
                feed_read.load_config(directory, explicit=True)

    def test_non_table_section_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "config.toml"
            bad.write_text('film_scan = "oops"\n', encoding="utf-8", newline="\n")
            with self.assertRaises(feed_read.ConfigError):
                feed_read.load_config(bad, explicit=True)

    def test_non_string_value_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "config.toml"
            bad.write_text(
                "[film_scan]\nusername = 123\n", encoding="utf-8", newline="\n"
            )
            with self.assertRaises(feed_read.ConfigError):
                feed_read.load_config(bad, explicit=True)

    def test_write_and_load_round_trip_and_mode_0600(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "nested" / "config.toml"
            cfg = feed_read.MediaFeedsConfig(
                output_dir="~/site/src/data",
                film_username="sample_user",
                film_tmdb_token="sample-token-placeholder",
                book_user_id="42",
                book_csv_dir="~/exports",
                book_source="csv",
                book_key="sample-key-placeholder",
                album_library="~/Music/Albums",
                album_toolbox="~/src/apple-music-toolbox",
            )
            feed_read.write_config(cfg_path, cfg)
            loaded = feed_read.load_config(cfg_path, explicit=True)
            self.assertEqual(loaded, cfg)
            self.assertTrue(feed_read.config_has_secret(loaded))
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(cfg_path.parent.stat().st_mode), 0o700)
                mode = stat.S_IMODE(cfg_path.stat().st_mode)
                self.assertEqual(mode, 0o600)
            self.assertIsNone(feed_read.check_config_permissions(cfg_path))

    def test_empty_string_values_load_as_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text(
                '[film_scan]\nusername = "  "\ntmdb_token = ""\n',
                encoding="utf-8",
                newline="\n",
            )
            loaded = feed_read.load_config(cfg_path, explicit=True)
            self.assertIsNone(loaded.film_username)
            self.assertIsNone(loaded.film_tmdb_token)
            self.assertFalse(feed_read.config_has_secret(loaded))

    def test_load_config_uses_default_path_when_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            cfg_path = fake_home / ".config" / "media_feeds" / "config.toml"
            feed_read.write_config(
                cfg_path, feed_read.MediaFeedsConfig(film_username="from_default")
            )
            with mock.patch.object(Path, "home", return_value=fake_home):
                loaded = feed_read.load_config(None)
                self.assertEqual(loaded.film_username, "from_default")

    def test_check_config_permissions_warns_on_permissive_mode(self) -> None:
        if sys.platform == "win32":
            self.skipTest("POSIX mode bits only")
        with tempfile.TemporaryDirectory() as tmp:
            spaced = Path(tmp) / "my config dir"
            spaced.mkdir()
            cfg_path = spaced / "config.toml"
            cfg_path.write_text("[film_scan]\n", encoding="utf-8", newline="\n")
            os.chmod(cfg_path, 0o644)
            warning = feed_read.check_config_permissions(cfg_path)
            self.assertIsNotNone(warning)
            assert warning is not None
            self.assertIn(f"chmod 600 '{cfg_path}'", warning)

    def test_render_config_toml_redacts_secrets_when_requested(self) -> None:
        cfg = feed_read.MediaFeedsConfig(
            film_username="sample_user",
            film_tmdb_token="top-secret-value",
            book_key="book-secret-value",
        )
        redacted = feed_read.render_config_toml(cfg, redact_secrets=True)
        self.assertNotIn("top-secret-value", redacted)
        self.assertNotIn("book-secret-value", redacted)
        self.assertIn("<redacted>", redacted)
        self.assertIn("sample_user", redacted)

    def test_write_config_cleans_up_temp_file_on_replace_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            with (
                mock.patch("os.replace", side_effect=OSError("boom")),
                self.assertRaises(OSError),
            ):
                feed_read.write_config(cfg_path, feed_read.MediaFeedsConfig())
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_resolve_output_path_precedence(self) -> None:
        self.assertEqual(
            feed_read.resolve_output_path(
                "custom/out.json", "src/data/films.json", "/cfg/data"
            ),
            Path("custom/out.json"),
        )
        self.assertEqual(
            feed_read.resolve_output_path(None, "src/data/films.json", "/cfg/data"),
            Path("/cfg/data/films.json"),
        )
        self.assertEqual(
            feed_read.resolve_output_path(None, "src/data/films.json", None),
            Path("src/data/films.json"),
        )

    def test_write_config_does_not_chmod_existing_shared_parent_dir(self) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / "shared"
            shared.mkdir()
            if sys.platform != "win32":
                os.chmod(shared, 0o755)
            cfg_path = shared / "custom.toml"
            with mock.patch.object(
                feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
            ) as give_dir:
                feed_read.write_config(
                    cfg_path, feed_read.MediaFeedsConfig(film_username="shared_user")
                )
            give_dir.assert_not_called()
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE(cfg_path.stat().st_mode), 0o600)

    def test_write_config_chmods_existing_default_config_dir_when_not_symlink(
        self,
    ) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            default_dir = fake_home / ".config" / "media_feeds"
            default_dir.mkdir(parents=True)
            if sys.platform != "win32":
                os.chmod(default_dir, 0o755)
            cfg_path = default_dir / "config.toml"
            with (
                mock.patch.object(Path, "home", return_value=fake_home),
                mock.patch.object(
                    feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
                ) as give_dir,
            ):
                feed_read.write_config(
                    cfg_path, feed_read.MediaFeedsConfig(film_username="default_user")
                )
            give_dir.assert_called_once_with(default_dir)
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(default_dir.stat().st_mode), 0o700)

    def test_write_config_skips_chmod_when_default_config_dir_is_symlink(self) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            default_dir = fake_home / ".config" / "media_feeds"
            default_dir.mkdir(parents=True)
            cfg_path = default_dir / "config.toml"
            with (
                mock.patch.object(Path, "home", return_value=fake_home),
                mock.patch.object(Path, "is_symlink", return_value=True),
                mock.patch.object(
                    feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
                ) as give_dir,
            ):
                feed_read.write_config(
                    cfg_path, feed_read.MediaFeedsConfig(film_username="symlink_user")
                )
            give_dir.assert_not_called()

    def test_write_config_does_not_chmod_relative_cwd_parent(self) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = Path.cwd()
            try:
                os.chdir(tmp)
                with mock.patch.object(
                    feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
                ) as give_dir:
                    feed_read.write_config(
                        Path("local.toml"),
                        feed_read.MediaFeedsConfig(film_username="cwd_user"),
                    )
                give_dir.assert_not_called()
                self.assertTrue((Path(tmp) / "local.toml").is_file())
            finally:
                os.chdir(old_cwd)

    def test_write_config_skips_chmod_when_default_dir_uses_dotdot_traversal(
        self,
    ) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            default_dir = fake_home / ".config" / "media_feeds"
            (default_dir / "sublink").mkdir(parents=True)
            cfg_path = default_dir / "sublink" / ".." / "config.toml"
            with (
                mock.patch.object(Path, "home", return_value=fake_home),
                mock.patch.object(
                    feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
                ) as give_dir,
            ):
                feed_read.write_config(
                    cfg_path, feed_read.MediaFeedsConfig(film_username="dotdot_user")
                )
            give_dir.assert_not_called()
            self.assertTrue((default_dir / "config.toml").is_file())

    @posix_filesystem_only
    def test_write_config_does_not_chmod_shared_dir_via_real_symlink_dotdot(
        self,
    ) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "home"
            default_dir = fake_home / ".config" / "media_feeds"
            default_dir.mkdir(parents=True)
            shared_root = root / "shared"
            shared_child = shared_root / "nested"
            shared_child.mkdir(parents=True)
            os.chmod(shared_root, 0o755)
            (default_dir / "sublink").symlink_to(shared_child)
            cfg_path = default_dir / "sublink" / ".." / "config.toml"
            with (
                mock.patch.object(Path, "home", return_value=fake_home),
                mock.patch.object(
                    feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
                ) as give_dir,
            ):
                feed_read.write_config(
                    cfg_path, feed_read.MediaFeedsConfig(film_username="symlink_dotdot")
                )
            give_dir.assert_not_called()
            self.assertEqual(stat.S_IMODE(shared_root.stat().st_mode), 0o755)

    def test_toml_str_escapes_del_and_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg = feed_read.MediaFeedsConfig(film_username="name\x7fwith-del")
            rendered = feed_read.render_config_toml(cfg)
            self.assertIn("\\u007f", rendered)
            self.assertNotIn("\x7f", rendered)
            feed_read.write_config(cfg_path, cfg)
            loaded = feed_read.load_config(cfg_path, explicit=True)
            self.assertEqual(loaded.film_username, "name\x7fwith-del")

    def test_write_config_rejects_lone_surrogate_before_creating_temp_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "nested" / "config.toml"
            cfg = feed_read.MediaFeedsConfig(film_username="bad\ud800value")
            with self.assertRaises(feed_read.ConfigError):
                feed_read.write_config(cfg_path, cfg)
            self.assertFalse(cfg_path.parent.exists())

    def test_load_config_raises_on_dangling_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dangling = Path(tmp) / "config.toml"
            with mock.patch.object(Path, "is_symlink", return_value=True):
                with self.assertRaisesRegex(feed_read.ConfigError, "broken symlink"):
                    feed_read.load_config(dangling, explicit=False)

    def test_write_config_skips_chmod_when_ancestor_under_home_is_symlink(self) -> None:
        import feed_config

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp)
            dot_config = fake_home / ".config"
            default_dir = dot_config / "media_feeds"
            default_dir.mkdir(parents=True)
            cfg_path = default_dir / "config.toml"
            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(path: Path) -> bool:
                if os.path.abspath(path) == os.path.abspath(dot_config):
                    return True
                return orig_is_symlink(path)

            with (
                mock.patch.object(Path, "home", return_value=fake_home),
                mock.patch.object(
                    Path, "is_symlink", autospec=True, side_effect=fake_is_symlink
                ),
                mock.patch.object(
                    feed_config, "_give_dir_mode", wraps=feed_config._give_dir_mode
                ) as give_dir,
            ):
                feed_read.write_config(
                    cfg_path, feed_read.MediaFeedsConfig(film_username="ancestor_link")
                )
            give_dir.assert_not_called()


if __name__ == "__main__":  # pragma: no cover - test entry point
    unittest.main()
