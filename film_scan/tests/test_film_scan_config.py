"""Tests for film_scan shared config file support and precedence."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

import film_scan
import feed_read  # noqa: E402 - available after film_scan's sys.path bootstrap

_FIXTURE = (
    Path(__file__).resolve().parent.parent / "fixtures" / "diary.xml"
).read_bytes()


def _fake_fetch(_url: str, _timeout: float) -> bytes:
    return _FIXTURE


def _no_director(_tmdb_id: str) -> str | None:
    return None


def _fake_poster_fetch(_url: str, _timeout: float, headers: Mapping[str, str]) -> bytes:
    del headers
    return json.dumps({"poster_path": "/sample.jpg"}).encode("utf-8")


class FilmScanConfigTest(unittest.TestCase):
    def test_config_supplies_username_token_and_output_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "site_data"
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(out_dir),
                    film_username="cfg_user",
                    film_tmdb_token="cfg-token-placeholder",
                ),
            )
            seen_urls: list[str] = []
            seen_auth: list[str] = []

            def capture_fetch(url: str, timeout: float) -> bytes:
                del timeout
                seen_urls.append(url)
                return _FIXTURE

            def capture_poster(
                url: str, timeout: float, headers: Mapping[str, str]
            ) -> bytes:
                del url, timeout
                seen_auth.append(headers.get("Authorization", ""))
                return json.dumps({"poster_path": "/fromcfg.jpg"}).encode("utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stdout(stdout),
                contextlib.redirect_stderr(stderr),
            ):
                code = film_scan.main(
                    ["--config", str(cfg_path), "--no-director"],
                    fetch=capture_fetch,
                    lookup=_no_director,
                    poster_fetch=capture_poster,
                )
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(seen_urls, ["https://letterboxd.com/cfg_user/rss/"])
            self.assertEqual(seen_auth, ["Bearer cfg-token-placeholder"])
            written = out_dir / "films.json"
            self.assertTrue(written.is_file())
            records = json.loads(written.read_text(encoding="utf-8"))
            self.assertEqual(
                records[0]["poster"], f"{film_scan.TMDB_IMAGE_BASE}/fromcfg.jpg"
            )

    def test_env_and_cli_override_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            explicit_out = root / "explicit.json"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(root / "unused_dir"),
                    film_username="cfg_user",
                    film_tmdb_token="cfg-token",
                ),
            )
            seen_urls: list[str] = []
            seen_auth: list[str] = []

            def capture_fetch(url: str, timeout: float) -> bytes:
                del timeout
                seen_urls.append(url)
                return _FIXTURE

            def capture_poster(
                url: str, timeout: float, headers: Mapping[str, str]
            ) -> bytes:
                del url, timeout
                seen_auth.append(headers.get("Authorization", ""))
                return json.dumps({"poster_path": "/env.jpg"}).encode("utf-8")

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        film_scan.USERNAME_ENV: "env_user",
                        film_scan.TMDB_TOKEN_ENV: "env-token",
                    },
                    clear=True,
                ),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code = film_scan.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--username",
                        "cli_user",
                        "--output",
                        str(explicit_out),
                        "--no-director",
                    ],
                    fetch=capture_fetch,
                    lookup=_no_director,
                    poster_fetch=capture_poster,
                )
            self.assertEqual(code, 0)
            self.assertEqual(seen_urls, ["https://letterboxd.com/cli_user/rss/"])
            self.assertEqual(seen_auth, ["Bearer env-token"])
            self.assertTrue(explicit_out.is_file())

    def test_missing_explicit_config_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.toml"
            stderr = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                contextlib.redirect_stderr(stderr),
            ):
                code = film_scan.main(
                    ["--config", str(missing), "--username", "u", "--no-director"],
                    fetch=_fake_fetch,
                    lookup=_no_director,
                    poster_fetch=_fake_poster_fetch,
                )
            self.assertEqual(code, 2)
            self.assertIn("config", stderr.getvalue().lower())

    def test_explicit_empty_username_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for value in ("", "   "):
                with self.subTest(value=value):
                    stderr = io.StringIO()
                    with (
                        mock.patch.dict(
                            os.environ,
                            {
                                film_scan.USERNAME_ENV: "env_user",
                                "HOME": tmp,
                                "USERPROFILE": tmp,
                            },
                            clear=True,
                        ),
                        contextlib.redirect_stderr(stderr),
                        self.assertRaises(SystemExit) as ctx,
                    ):
                        film_scan.main(
                            ["--username", value, "--no-director"],
                            fetch=_fake_fetch,
                            lookup=_no_director,
                            poster_fetch=_fake_poster_fetch,
                        )
                    self.assertEqual(ctx.exception.code, 2)
                    self.assertIn("must not be empty", stderr.getvalue())

    def test_whitespace_only_tmdb_token_env_falls_back_or_omits_posters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_omit = root / "omit.json"
            stderr_omit = io.StringIO()

            def forbid_poster(
                _url: str, _timeout: float, _headers: Mapping[str, str]
            ) -> bytes:
                raise AssertionError("poster_fetch should not be called")

            with (
                mock.patch.dict(
                    os.environ,
                    {
                        film_scan.TMDB_TOKEN_ENV: "   ",
                        "HOME": tmp,
                        "USERPROFILE": tmp,
                    },
                    clear=True,
                ),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(stderr_omit),
            ):
                code = film_scan.main(
                    [
                        "--username",
                        "u",
                        "--output",
                        str(out_omit),
                        "--no-director",
                    ],
                    fetch=_fake_fetch,
                    lookup=_no_director,
                    poster_fetch=forbid_poster,
                )
            self.assertEqual(code, 0)
            self.assertIn(
                f"{film_scan.TMDB_TOKEN_ENV} is unset", stderr_omit.getvalue()
            )
            records = json.loads(out_omit.read_text(encoding="utf-8"))
            self.assertIsNone(records[0]["poster"])

            cfg_path = root / "config.toml"
            out_cfg = root / "cfg.json"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    film_username="cfg_user",
                    film_tmdb_token="cfg-token",
                ),
            )
            seen_auth: list[str] = []

            def capture_poster(
                url: str, timeout: float, headers: Mapping[str, str]
            ) -> bytes:
                del url, timeout
                seen_auth.append(headers.get("Authorization", ""))
                return json.dumps({"poster_path": "/fallback.jpg"}).encode("utf-8")

            with (
                mock.patch.dict(
                    os.environ,
                    {film_scan.TMDB_TOKEN_ENV: " \t "},
                    clear=True,
                ),
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                code_cfg = film_scan.main(
                    [
                        "--config",
                        str(cfg_path),
                        "--output",
                        str(out_cfg),
                        "--no-director",
                    ],
                    fetch=_fake_fetch,
                    lookup=_no_director,
                    poster_fetch=capture_poster,
                )
            self.assertEqual(code_cfg, 0)
            self.assertEqual(seen_auth, ["Bearer cfg-token"])


if __name__ == "__main__":  # pragma: no cover - test entry point
    unittest.main()
