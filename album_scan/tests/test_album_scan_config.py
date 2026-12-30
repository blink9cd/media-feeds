"""Tests for album_scan shared config file support and precedence."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import album_scan
import feed_read


def _no_fetch(_url: str, _timeout: float) -> bytes:
    raise AssertionError("network fetch not expected")


def _no_run(_argv: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
    raise AssertionError("osascript not expected")


class AlbumScanConfigTest(unittest.TestCase):
    def test_config_supplies_library_and_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "Library"
            album_dir = library / "Sample Artist" / "Sample Album"
            album_dir.mkdir(parents=True)
            out_dir = root / "site_data"
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(out_dir),
                    album_library=str(library),
                ),
            )
            stderr = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {"HOME": str(root), "USERPROFILE": str(root)},
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr),
            ):
                code = album_scan.main(
                    ["--config", str(cfg_path), "--no-artwork", "--no-favorites"],
                    fetch=_no_fetch,
                    run=_no_run,
                )
            self.assertEqual(code, 0, stderr.getvalue())
            written = out_dir / "albums.json"
            self.assertTrue(written.is_file())
            records = json.loads(written.read_text(encoding="utf-8"))
            self.assertEqual(records[0]["artist"], "Sample Artist")

    def test_cli_library_and_output_override_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "CliLibrary"
            (library / "Cli Artist" / "Cli Album").mkdir(parents=True)
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(root / "unused_dir"),
                    album_library=str(root / "nonexistent_library"),
                ),
            )
            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = album_scan.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--library",
                        str(library),
                        "--output",
                        "-",
                        "--no-artwork",
                        "--no-favorites",
                    ],
                    fetch=_no_fetch,
                    run=_no_run,
                )
            self.assertEqual(code, 0, stderr.getvalue())
            records = json.loads(stdout.getvalue())
            self.assertEqual(records[0]["artist"], "Cli Artist")

    def test_config_supplies_toolbox_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_toolbox = root / "bad_toolbox"
            bad_toolbox.mkdir()
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(album_toolbox=str(bad_toolbox)),
            )
            stderr = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {"HOME": str(root), "USERPROFILE": str(root)},
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr),
            ):
                code = album_scan.main(
                    ["--config", str(cfg_path), "--source", "music"],
                    fetch=_no_fetch,
                    run=_no_run,
                )
            self.assertEqual(code, 2)
            self.assertIn("bad_toolbox", stderr.getvalue())

    def test_missing_explicit_config_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.toml"
            stderr = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {"HOME": tmp, "USERPROFILE": tmp},
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr),
            ):
                code = album_scan.main(
                    ["--config", str(missing), "--no-artwork", "--no-favorites"],
                    fetch=_no_fetch,
                    run=_no_run,
                )
            self.assertEqual(code, 2)
            self.assertIn("config", stderr.getvalue().lower())

    def test_explicit_empty_library_or_toolbox_exits_2(self) -> None:
        for flag in ("--library", "--toolbox"):
            for value in ("", "   "):
                with self.subTest(flag=flag, value=value):
                    stderr = io.StringIO()
                    with (
                        contextlib.redirect_stderr(stderr),
                        self.assertRaises(SystemExit) as ctx,
                    ):
                        album_scan.main(
                            [flag, value, "--no-artwork", "--no-favorites"],
                            fetch=_no_fetch,
                            run=_no_run,
                        )
                    self.assertEqual(ctx.exception.code, 2)
                    self.assertIn("must not be empty", stderr.getvalue())

    def test_whitespace_only_toolbox_env_falls_back_to_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_toolbox = root / "bad_toolbox"
            bad_toolbox.mkdir()
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(album_toolbox=str(bad_toolbox)),
            )
            stderr = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        "APPLE_MUSIC_TOOLBOX": "   ",
                        "HOME": str(root),
                        "USERPROFILE": str(root),
                    },
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr),
            ):
                code = album_scan.main(
                    ["--config", str(cfg_path), "--source", "music"],
                    fetch=_no_fetch,
                    run=_no_run,
                )
            self.assertEqual(code, 2)
            self.assertIn("bad_toolbox", stderr.getvalue())


if __name__ == "__main__":  # pragma: no cover - test entry point
    unittest.main()
