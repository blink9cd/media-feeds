"""Tests for book_scan shared config file support and precedence."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import book_scan
import feed_read

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
_WIDGET = (_FIXTURES / "widget_response.txt").read_bytes()
_SHELF = (_FIXTURES / "shelf.xml").read_bytes()
_CSV_TEXT = (_FIXTURES / "library_export.csv").read_text(encoding="utf-8")


def _no_fetch(_url: str, _timeout: float) -> bytes:
    raise AssertionError("network fetch not expected")


class BookScanConfigTest(unittest.TestCase):
    def test_config_supplies_widget_user_id_and_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "site_data"
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(out_dir),
                    book_user_id="99999",
                ),
            )
            seen_urls: list[str] = []

            def capture_fetch(url: str, timeout: float) -> bytes:
                del timeout
                seen_urls.append(url)
                return _WIDGET

            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = book_scan.main(
                    ["--config", str(cfg_path), "--no-cover-lookup"],
                    fetch=capture_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(len(seen_urls), 1)
            self.assertIn("99999", seen_urls[0])
            written = out_dir / "books.json"
            self.assertTrue(written.is_file())
            self.assertTrue(json.loads(written.read_text(encoding="utf-8")))

    def test_config_supplies_csv_source_and_csv_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_dir = root / "exports"
            csv_dir.mkdir()
            (csv_dir / "goodreads_library_export.csv").write_text(
                _CSV_TEXT, encoding="utf-8", newline="\n"
            )
            out_dir = root / "data"
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(out_dir),
                    book_source="csv",
                    book_csv_dir=str(csv_dir),
                ),
            )
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = book_scan.main(
                    ["--config", str(cfg_path), "--no-cover-lookup"],
                    fetch=_no_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(code, 0)
            self.assertTrue((out_dir / "books.json").is_file())

    def test_config_supplies_rss_key_and_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_file = root / "books.json"
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    book_user_id="111",
                    book_source="rss",
                    book_key="cfg-key",
                ),
            )
            seen_urls: list[str] = []

            def capture_fetch(url: str, timeout: float) -> bytes:
                del timeout
                seen_urls.append(url)
                return _SHELF

            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = book_scan.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--output",
                        str(out_file),
                        "--no-cover-lookup",
                    ],
                    fetch=capture_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(code, 0)
            self.assertIn("key=cfg-key", seen_urls[0])

    def test_invalid_config_source_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(book_source="bogus"),
            )
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                book_scan.main(
                    ["--config", str(cfg_path), "--no-cover-lookup"],
                    fetch=_no_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(ctx.exception.code, 2)
            err_text = stderr.getvalue()
            self.assertIn("book_scan.source", err_text)
            self.assertNotIn("BOOK_SCAN_SOURCE", err_text)
            self.assertNotIn("bogus", err_text)

    def test_missing_explicit_config_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.toml"
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stderr(stderr),
            ):
                code = book_scan.main(
                    ["--config", str(missing), "--no-cover-lookup"],
                    fetch=_no_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(code, 2)
            self.assertIn("config", stderr.getvalue().lower())

    def test_explicit_empty_user_id_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for value in ("", "   "):
                with self.subTest(value=value):
                    stderr = io.StringIO()
                    with (
                        mock.patch.dict(
                            os.environ,
                            {
                                book_scan.USER_ID_ENV: "99999",
                                "HOME": tmp,
                                "USERPROFILE": tmp,
                            },
                            clear=True,
                        ),
                        contextlib.redirect_stderr(stderr),
                        self.assertRaises(SystemExit) as ctx,
                    ):
                        book_scan.main(
                            ["--user-id", value, "--no-cover-lookup"],
                            fetch=_no_fetch,
                            cover_fetch=_no_fetch,
                        )
                    self.assertEqual(ctx.exception.code, 2)
                    self.assertIn("must not be empty", stderr.getvalue())

    def test_explicit_empty_key_exits_2_and_whitespace_env_falls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for value in ("", "   "):
                with self.subTest(value=value):
                    stderr = io.StringIO()
                    with (
                        mock.patch.dict(
                            os.environ,
                            {
                                book_scan.USER_ID_ENV: "99999",
                                "HOME": tmp,
                                "USERPROFILE": tmp,
                            },
                            clear=True,
                        ),
                        contextlib.redirect_stderr(stderr),
                        self.assertRaises(SystemExit) as ctx,
                    ):
                        book_scan.main(
                            [
                                "--source",
                                "rss",
                                "--key",
                                value,
                                "--no-cover-lookup",
                            ],
                            fetch=_no_fetch,
                            cover_fetch=_no_fetch,
                        )
                    self.assertEqual(ctx.exception.code, 2)
                    self.assertIn("must not be empty", stderr.getvalue())

            cfg_path = root / "config.toml"
            out_file = root / "books.json"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    book_user_id="111",
                    book_source="rss",
                    book_key="cfg-key",
                ),
            )
            seen_urls: list[str] = []

            def capture_fetch(url: str, timeout: float) -> bytes:
                del timeout
                seen_urls.append(url)
                return _SHELF

            with (
                mock.patch.dict(os.environ, {book_scan.KEY_ENV: "   "}, clear=True),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = book_scan.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--output",
                        str(out_file),
                        "--no-cover-lookup",
                    ],
                    fetch=capture_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(code, 0)
            self.assertIn("key=cfg-key", seen_urls[0])

    def test_whitespace_only_source_and_csv_dir_env_fall_back_to_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_dir = root / "exports"
            csv_dir.mkdir()
            (csv_dir / "goodreads_library_export.csv").write_text(
                _CSV_TEXT, encoding="utf-8", newline="\n"
            )
            out_file = root / "books.json"
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    book_source="csv",
                    book_csv_dir=str(csv_dir),
                ),
            )
            with (
                mock.patch.dict(
                    os.environ,
                    {
                        book_scan.SOURCE_ENV: "   ",
                        book_scan.CSV_DIR_ENV: " \t ",
                    },
                    clear=True,
                ),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = book_scan.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--output",
                        str(out_file),
                        "--no-cover-lookup",
                    ],
                    fetch=_no_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(code, 0)
            self.assertTrue(out_file.is_file())

            stderr = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {book_scan.SOURCE_ENV: " csv "},
                    clear=True,
                ),
                contextlib.redirect_stderr(stderr),
                self.assertRaises(SystemExit) as ctx,
            ):
                book_scan.main(
                    ["--config", str(cfg_path), "--no-cover-lookup"],
                    fetch=_no_fetch,
                    cover_fetch=_no_fetch,
                )
            self.assertEqual(ctx.exception.code, 2)
            self.assertIn(book_scan.SOURCE_ENV, stderr.getvalue())


if __name__ == "__main__":  # pragma: no cover - test entry point
    unittest.main()
