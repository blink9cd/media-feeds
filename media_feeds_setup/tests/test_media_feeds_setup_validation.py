"""Regression tests for media_feeds_setup validation and error handling."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TOOL_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_TOOL_ROOT))
sys.path.insert(0, str(_TOOL_ROOT.parent / "feed_read"))

import feed_read  # noqa: E402 - follows sys.path bootstrap above
import media_feeds_setup  # noqa: E402 - follows sys.path bootstrap above


def _run_doctor(cfg_path: Path, env: dict[str, str]) -> tuple[int, str]:
    buf = io.StringIO()
    with (
        mock.patch.dict(os.environ, env, clear=True),
        mock.patch("importlib.util.find_spec", return_value=object()),
        mock.patch.object(
            media_feeds_setup, "_find_sibling_toolbox", return_value=None
        ),
        contextlib.redirect_stdout(buf),
    ):
        rc = media_feeds_setup.main(["--mode", "doctor", "--config", str(cfg_path)])
    return rc, buf.getvalue()


class MediaFeedsSetupValidationTest(unittest.TestCase):
    def test_doctor_rejects_invalid_and_non_canonical_book_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(film_username="sample_user"),
            )
            for bad_source in ("bogus", "CSV", " csv ", "RSS", " widget ", "Both"):
                with self.subTest(source=bad_source):
                    rc, out = _run_doctor(cfg_path, {"BOOK_SCAN_SOURCE": bad_source})
                    self.assertEqual(rc, 1)
                    self.assertIn("[MISSING] book_scan source is invalid:", out)
                    self.assertNotIn("not required for source", out)

    def test_doctor_validates_widget_rss_and_both_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    film_username="sample_user",
                    book_user_id="12345",
                ),
            )
            for source in ("widget", "rss"):
                with self.subTest(source=source):
                    rc, out = _run_doctor(cfg_path, {"BOOK_SCAN_SOURCE": source})
                    self.assertEqual(rc, 0, out)
                    self.assertNotIn("source is invalid", out)

            rc_both_missing, out_both_missing = _run_doctor(
                cfg_path, {"BOOK_SCAN_SOURCE": "both"}
            )
            self.assertEqual(rc_both_missing, 1)
            self.assertIn("[MISSING] Goodreads CSV dir unset", out_both_missing)

            csv_dir = root / "exports"
            csv_dir.mkdir()
            (csv_dir / "books.csv").write_text(
                "Title\n", encoding="utf-8", newline="\n"
            )
            rc_both_ok, out_both_ok = _run_doctor(
                cfg_path,
                {"BOOK_SCAN_SOURCE": "both", "BOOK_SCAN_CSV_DIR": str(csv_dir)},
            )
            self.assertEqual(rc_both_ok, 0, out_both_ok)

    def test_init_rejects_unpaired_surrogate_in_preview_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            # Surrogate in a plain field fails during render_config_toml preview.
            answers_plain = iter(["bad\ud800user", "42", "", "", "", ""])
            stderr_plain = io.StringIO()
            with contextlib.redirect_stderr(stderr_plain):
                rc_plain = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path)],
                    prompt=lambda _p: next(answers_plain),
                    secret_prompt=lambda _p: "",
                    confirm=lambda _p: False,
                )
            self.assertEqual(rc_plain, 2)
            self.assertIn("media_feeds_setup:", stderr_plain.getvalue())
            self.assertFalse(cfg_path.exists())

            # Surrogate in a redacted secret passes preview but fails in _write_or_error.
            answers_secret = iter(["good_user", "42", "", "", "", ""])
            stderr_secret = io.StringIO()
            with contextlib.redirect_stderr(stderr_secret):
                rc_secret = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path), "--apply"],
                    prompt=lambda _p: next(answers_secret),
                    secret_prompt=lambda _p: "bad\ud800token",
                )
            self.assertEqual(rc_secret, 2)
            self.assertIn("could not write", stderr_secret.getvalue())
            self.assertFalse(cfg_path.exists())

    def test_doctor_treats_whitespace_only_user_env_vars_as_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty_cfg = root / "empty.toml"
            feed_read.write_config(empty_cfg, feed_read.MediaFeedsConfig())
            rc_missing, out_missing = _run_doctor(
                empty_cfg,
                {"FILM_SCAN_USERNAME": "   ", "BOOK_SCAN_USER_ID": " \t "},
            )
            self.assertEqual(rc_missing, 1)
            self.assertIn("[MISSING] film_scan username unset", out_missing)
            self.assertIn("[MISSING] book_scan user id unset", out_missing)

            filled_cfg = root / "filled.toml"
            feed_read.write_config(
                filled_cfg,
                feed_read.MediaFeedsConfig(
                    film_username="sample_user",
                    book_user_id="12345",
                ),
            )
            rc_fallback, out_fallback = _run_doctor(
                filled_cfg,
                {"FILM_SCAN_USERNAME": "   ", "BOOK_SCAN_USER_ID": "   "},
            )
            self.assertEqual(rc_fallback, 0, out_fallback)
            self.assertIn("[OK] film_scan Letterboxd username configured", out_fallback)
            self.assertIn("[OK] book_scan Goodreads user id configured", out_fallback)

    def test_doctor_treats_whitespace_only_optional_env_vars_as_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws_env = {
                "FILM_SCAN_TMDB_TOKEN": "   ",
                "BOOK_SCAN_SOURCE": " \t ",
                "BOOK_SCAN_CSV_DIR": "   ",
                "APPLE_MUSIC_TOOLBOX": "   ",
            }
            bare_cfg = root / "bare.toml"
            feed_read.write_config(
                bare_cfg,
                feed_read.MediaFeedsConfig(
                    film_username="sample_user",
                    book_user_id="12345",
                ),
            )
            rc_bare, out_bare = _run_doctor(bare_cfg, ws_env)
            self.assertEqual(rc_bare, 0, out_bare)
            self.assertIn("[WARN] FILM_SCAN_TMDB_TOKEN unset", out_bare)
            self.assertIn("[WARN] Goodreads CSV dir unset", out_bare)
            self.assertIn("[WARN] apple-music-toolbox not found", out_bare)
            self.assertNotIn("source is invalid", out_bare)

            csv_dir = root / "exports"
            csv_dir.mkdir()
            (csv_dir / "books.csv").write_text(
                "Title\n", encoding="utf-8", newline="\n"
            )
            toolbox = root / "toolbox"
            for mod in ("recently_added", "album_stats"):
                (toolbox / mod).mkdir(parents=True)
                (toolbox / mod / f"{mod}.py").write_bytes(b"")
            filled_cfg = root / "filled.toml"
            feed_read.write_config(
                filled_cfg,
                feed_read.MediaFeedsConfig(
                    film_username="sample_user",
                    film_tmdb_token="cfg-token",
                    book_source="csv",
                    book_csv_dir=str(csv_dir),
                    album_toolbox=str(toolbox),
                ),
            )
            rc_filled, out_filled = _run_doctor(filled_cfg, ws_env)
            self.assertEqual(rc_filled, 0, out_filled)
            self.assertIn("[OK] film_scan TMDB token configured", out_filled)
            self.assertIn("not required for source 'csv'", out_filled)
            self.assertIn("[OK] Goodreads CSV dir ready:", out_filled)
            self.assertIn("[OK] apple-music-toolbox ready:", out_filled)

    def test_doctor_csv_source_skips_book_user_and_requires_csv_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    film_username="sample_user", book_source="csv"
                ),
            )
            code, out = _run_doctor(cfg_path, {})
            self.assertEqual(code, 1)
            self.assertIn("not required for source 'csv'", out)
            self.assertIn("[MISSING] Goodreads CSV dir unset", out)
            self.assertIn("csv or both", out)
            csv_dir = root / "exports"
            csv_dir.mkdir()
            (csv_dir / "books.csv").write_text(
                "Title\n", encoding="utf-8", newline="\n"
            )
            code2, out2 = _run_doctor(cfg_path, {"BOOK_SCAN_CSV_DIR": str(csv_dir)})
            self.assertEqual(code2, 0, out2)

    def test_doctor_dangling_symlink_config_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dangling = Path(tmp) / "config.toml"
            stderr = io.StringIO()
            with (
                mock.patch.object(Path, "is_symlink", return_value=True),
                contextlib.redirect_stderr(stderr),
            ):
                code = media_feeds_setup.main(
                    ["--mode", "doctor", "--config", str(dangling)]
                )
            self.assertEqual(code, 2)
            self.assertIn("broken symlink", stderr.getvalue())


if __name__ == "__main__":  # pragma: no cover - test entry point
    unittest.main()
