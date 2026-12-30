"""Tests for media_feeds_setup (--mode init and --mode doctor)."""

from __future__ import annotations

import contextlib
import io
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(0, str(_HERE.parent / "feed_read"))

import feed_read  # noqa: E402
import media_feeds_setup  # noqa: E402


def _make_toolbox(root: Path) -> Path:
    toolbox = root / "apple-music-toolbox"
    for mod in ("recently_added", "album_stats"):
        folder = toolbox / mod
        folder.mkdir(parents=True)
        (folder / f"{mod}.py").write_text("# stub\n", encoding="utf-8", newline="\n")
    return toolbox


class MediaFeedsSetupInitTest(unittest.TestCase):
    def test_init_dry_run_does_not_write_and_redacts_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            answers = iter(
                [
                    "sample_user",
                    "42",
                    "~/exports",
                    "~/Music/Albums",
                    "",
                    "~/site/src/data",
                ]
            )
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path)],
                    prompt=lambda _p: next(answers),
                    secret_prompt=lambda _p: "secret-tmdb-token",
                    confirm=lambda _p: False,
                )
            self.assertEqual(code, 0)
            self.assertFalse(cfg_path.exists())
            out = stdout.getvalue()
            self.assertIn("dry run", out.lower())
            self.assertIn("<redacted>", out)
            self.assertNotIn("secret-tmdb-token", out)

    def test_init_apply_writes_config_with_mode_0600(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "sub" / "config.toml"
            answers = iter(
                [
                    "sample_user",
                    "99",
                    "~/exports",
                    "~/Music/Albums",
                    "~/src/apple-music-toolbox",
                    "~/site/src/data",
                ]
            )
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path), "--apply"],
                    prompt=lambda _p: next(answers),
                    secret_prompt=lambda _p: "secret-tmdb-token",
                )
            self.assertEqual(code, 0)
            self.assertTrue(cfg_path.is_file())
            loaded = feed_read.load_config(cfg_path, explicit=True)
            self.assertEqual(loaded.film_username, "sample_user")
            self.assertEqual(loaded.film_tmdb_token, "secret-tmdb-token")
            self.assertEqual(loaded.book_user_id, "99")
            self.assertEqual(loaded.book_csv_dir, "~/exports")
            self.assertEqual(loaded.album_library, "~/Music/Albums")
            self.assertEqual(loaded.album_toolbox, "~/src/apple-music-toolbox")
            self.assertEqual(loaded.output_dir, "~/site/src/data")
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(cfg_path.stat().st_mode), 0o600)

    def test_init_interactive_confirm_writes_and_keeps_existing_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    film_username="existing_user",
                    film_tmdb_token="existing-token",
                ),
            )
            answers = iter(["", "", "", "", "", ""])
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path)],
                    prompt=lambda _p: next(answers),
                    secret_prompt=lambda _p: "",
                    confirm=lambda _p: True,
                )
            self.assertEqual(code, 0)
            loaded = feed_read.load_config(cfg_path, explicit=True)
            self.assertEqual(loaded.film_username, "existing_user")
            self.assertEqual(loaded.film_tmdb_token, "existing-token")

    def test_init_invalid_existing_config_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text("[broken\n", encoding="utf-8", newline="\n")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path)]
                )
            self.assertEqual(code, 2)
            self.assertIn("invalid TOML", stderr.getvalue())

    def test_init_write_oserror_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            answers = iter(["u", "1", "", "", "", ""])
            stderr = io.StringIO()
            with (
                mock.patch.object(
                    feed_read, "write_config", side_effect=OSError("permission denied")
                ),
                contextlib.redirect_stderr(stderr),
            ):
                code = media_feeds_setup.main(
                    ["--mode", "init", "--config", str(cfg_path), "--apply"],
                    prompt=lambda _p: next(answers),
                    secret_prompt=lambda _p: "",
                )
            self.assertEqual(code, 2)
            self.assertIn("could not write", stderr.getvalue())


class MediaFeedsSetupDoctorTest(unittest.TestCase):
    def test_doctor_all_ok_exits_0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_dir = root / "exports"
            csv_dir.mkdir()
            (csv_dir / "export.csv").write_text(
                "Title\n", encoding="utf-8", newline="\n"
            )
            out_dir = root / "out"
            out_dir.mkdir()
            toolbox = _make_toolbox(root)
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(out_dir),
                    film_username="sample_user",
                    film_tmdb_token="sample-token",
                    book_user_id="12345",
                    book_csv_dir=str(csv_dir),
                    album_toolbox=str(toolbox),
                ),
            )
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch(
                    "importlib.util.find_spec",
                    return_value=object(),
                ),
                contextlib.redirect_stdout(stdout),
            ):
                code = media_feeds_setup.main(
                    ["--mode", "doctor", "--config", str(cfg_path)]
                )
            self.assertEqual(code, 0, stdout.getvalue())
            out = stdout.getvalue()
            self.assertIn("[OK]", out)
            self.assertNotIn("sample-token", out)

    def test_doctor_missing_items_exits_1_with_actionable_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "missing.toml"
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("importlib.util.find_spec", return_value=None),
                mock.patch.object(
                    media_feeds_setup, "_find_sibling_toolbox", return_value=None
                ),
                contextlib.redirect_stdout(stdout),
            ):
                code = media_feeds_setup.main(
                    ["--mode", "doctor", "--config", str(cfg_path)]
                )
            self.assertEqual(code, 1)
            out = stdout.getvalue()
            self.assertIn("[MISSING]", out)
            self.assertIn("FILM_SCAN_USERNAME", out)
            self.assertIn("BOOK_SCAN_USER_ID", out)
            self.assertIn("pip install .", out)

    def test_doctor_warns_on_permissive_config_missing_csv_dir_and_empty_csv_dir(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty_csv = root / "empty_csv"
            empty_csv.mkdir()
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    output_dir=str(root / "no_parent" / "out"),
                    film_username="u",
                    book_user_id="1",
                    book_csv_dir=str(empty_csv),
                ),
            )
            if sys.platform != "win32":
                os.chmod(cfg_path, 0o644)
                perm_patch: contextlib.AbstractContextManager[object] = (
                    contextlib.nullcontext()
                )
            else:
                perm_patch = mock.patch.object(
                    feed_read,
                    "check_config_permissions",
                    return_value=f"config file has permissive mode 0o644; fix with: chmod 600 {cfg_path}",
                )
            stdout = io.StringIO()
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch("importlib.util.find_spec", return_value=object()),
                mock.patch.object(
                    media_feeds_setup, "_find_sibling_toolbox", return_value=None
                ),
                perm_patch,
                contextlib.redirect_stdout(stdout),
            ):
                code = media_feeds_setup.main(
                    ["--mode", "doctor", "--config", str(cfg_path)]
                )
            self.assertEqual(code, 0)
            out = stdout.getvalue()
            self.assertIn("no .csv files", out)
            self.assertIn("chmod 600", out)

    def test_doctor_missing_configured_csv_dir_exits_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            feed_read.write_config(
                cfg_path,
                feed_read.MediaFeedsConfig(
                    film_username="u",
                    book_user_id="1",
                    book_csv_dir=str(root / "does_not_exist"),
                ),
            )
            stdout = io.StringIO()
            with (
                mock.patch.dict(
                    os.environ,
                    {"HOME": str(root), "USERPROFILE": str(root)},
                    clear=True,
                ),
                mock.patch("importlib.util.find_spec", return_value=object()),
                contextlib.redirect_stdout(stdout),
            ):
                code = media_feeds_setup.main(
                    ["--mode", "doctor", "--config", str(cfg_path)]
                )
            self.assertEqual(code, 1)
            self.assertIn("does not exist", stdout.getvalue())

    def test_doctor_invalid_config_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text("[broken\n", encoding="utf-8", newline="\n")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = media_feeds_setup.main(
                    ["--mode", "doctor", "--config", str(cfg_path)]
                )
            self.assertEqual(code, 2)

    def test_doctor_rejects_apply_flag(self) -> None:
        stderr = io.StringIO()
        with (
            contextlib.redirect_stderr(stderr),
            self.assertRaises(SystemExit) as ctx,
        ):
            media_feeds_setup.main(["--mode", "doctor", "--apply"])
        self.assertEqual(ctx.exception.code, 2)

    def test_find_sibling_toolbox_finds_and_ignores_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_start = root / "media_feeds" / "media_feeds_setup" / "tool.py"
            fake_start.parent.mkdir(parents=True)
            self.assertIsNone(
                media_feeds_setup._find_sibling_toolbox(fake_start, stop_at=root)
            )
            self.assertIsNone(
                media_feeds_setup._find_sibling_toolbox(
                    fake_start, stop_at=root / "unrelated"
                )
            )
            tb = _make_toolbox(root)
            self.assertEqual(
                media_feeds_setup._find_sibling_toolbox(fake_start, stop_at=root), tb
            )

    def test_doctor_reports_invalid_configured_toolbox_and_sibling_toolbox(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_tb = root / "bad_tb"
            bad_tb.mkdir()
            with mock.patch.dict(os.environ, {}, clear=True):
                line = media_feeds_setup._check_toolbox(str(bad_tb))
            self.assertIn("invalid", line)
            good_tb = _make_toolbox(root)
            with (
                mock.patch.dict(os.environ, {}, clear=True),
                mock.patch.object(
                    media_feeds_setup, "_find_sibling_toolbox", return_value=good_tb
                ),
            ):
                line2 = media_feeds_setup._check_toolbox(None)
            self.assertIn("found beside checkout", line2)

    def test_default_confirm_non_tty_returns_false(self) -> None:
        with mock.patch("sys.stdin", io.StringIO("y\n")):
            self.assertFalse(media_feeds_setup._default_confirm("Write? "))

    def test_default_confirm_tty_reads_yes_and_no(self) -> None:
        fake_tty = mock.Mock()
        fake_tty.isatty.return_value = True
        with (
            mock.patch("sys.stdin", fake_tty),
            mock.patch("builtins.input", return_value="y"),
        ):
            self.assertTrue(media_feeds_setup._default_confirm("Write? "))
        with (
            mock.patch("sys.stdin", fake_tty),
            mock.patch("builtins.input", return_value="n"),
        ):
            self.assertFalse(media_feeds_setup._default_confirm("Write? "))

    def test_doctor_and_apple_source_parity_on_untrusted_toolboxes(self) -> None:
        album_src = _HERE.parent / "album_scan" / "src"
        cover_dir = _HERE.parent / "cover_art"
        for extra in (str(cover_dir), str(album_src)):
            if extra not in sys.path:
                sys.path.append(extra)
        import apple_source

        orig_stat = Path.stat
        uid_self = 4242
        private_dir = stat.S_IFDIR | 0o755
        private_file = stat.S_IFREG | 0o644

        def stat_as(uids: dict[str, int], modes: dict[str, int]) -> object:
            def fake(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
                uid = uids.get(path.name, uid_self)
                if path.name in modes:
                    mode = modes[path.name]
                else:
                    # Preserve dir vs regular file so Python 3.12's Path.is_dir()
                    # (which delegates to Path.stat()) still sees directories.
                    real_mode = orig_stat(path, follow_symlinks=follow_symlinks).st_mode
                    mode = private_dir if stat.S_ISDIR(real_mode) else private_file
                if stat.S_ISLNK(mode) and follow_symlinks:
                    mode = private_file
                return os.stat_result((mode, 0, 0, 0, uid, 0, 0, 0, 0, 0))

            return fake

        cases: list[tuple[str, dict[str, int], dict[str, int]]] = [
            ("different uid", {"recently_added": uid_self + 1}, {}),
            ("world-writable tool dir", {}, {"album_stats": stat.S_IFDIR | 0o777}),
            (
                "world-writable transitive src module",
                {},
                {"helper.py": stat.S_IFREG | 0o664},
            ),
            ("symlink inside toolbox", {}, {"helper.py": stat.S_IFLNK | 0o777}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tb = _make_toolbox(root)
            src_dir = tb / "recently_added" / "src"
            src_dir.mkdir()
            (src_dir / "helper.py").write_text(
                "# helper\n", encoding="utf-8", newline="\n"
            )
            fake_start = root / "media_feeds" / "media_feeds_setup" / "tool.py"
            fake_start.parent.mkdir(parents=True)

            for label, uids, modes in cases:
                with self.subTest(case=label):
                    fake_stat = stat_as(uids, modes)
                    with (
                        mock.patch.dict(os.environ, {}, clear=True),
                        mock.patch.object(
                            Path, "stat", autospec=True, side_effect=fake_stat
                        ),
                    ):
                        expected_reason = apple_source.untrusted_reason(tb, uid_self)
                        self.assertIsNotNone(expected_reason)
                        assert expected_reason is not None
                        line = media_feeds_setup._check_toolbox(
                            str(tb), user_id=lambda: uid_self
                        )
                        self.assertTrue(line.startswith("[WARN]"), line)
                        self.assertIn("untrusted", line)
                        self.assertIn(expected_reason, line)
                        self.assertIsNone(
                            media_feeds_setup._find_sibling_toolbox(
                                fake_start, stop_at=root, user_id=lambda: uid_self
                            )
                        )


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Fold sibling tests/ suites into this module's unittest run."""
    suite_dir = _HERE / "tests"
    grouped = loader.discover(
        str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
    )
    return unittest.TestSuite([tests, grouped])


if __name__ == "__main__":  # pragma: no cover - test entry point
    unittest.main()
