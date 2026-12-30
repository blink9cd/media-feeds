"""Transitive toolbox trust checks: nested modules, helper dirs, symlinks, containment.

Exercises `apple_source.untrusted_reason` across nested `src/` modules, sibling helper
directories (`bounded_run/`, `stdio_utf8/`, `help_formatter/`, `live_pid_guard/`),
top-level `.py` modules, symlinks, paths resolving outside the toolbox root, and
uninspectable entries.
"""

from __future__ import annotations

import os
import stat
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # for _seams beside this file

from _seams import posix_filesystem_only  # noqa: E402 - import follows the sys.path bootstrap above
import album_scan  # noqa: E402, F401 - runs its bootstrap to put src/ on sys.path
import apple_source  # noqa: E402 - import follows the sys.path bootstrap above

_UID = 4242
_PRIVATE_FILE = stat.S_IFREG | 0o644


def _make_toolbox(folder: Path) -> Path:
    """Create a minimal toolbox directory holding both required tool modules."""
    for name in ("recently_added", "album_stats"):
        (folder / name).mkdir(parents=True)
        (folder / name / f"{name}.py").write_bytes(b"")
    return folder


def _stat_as(uids: dict[str, int], modes: dict[str, int]) -> object:
    """Return a `Path.stat` stand-in keyed by each path's final component."""

    def fake(self: Path, **kwargs: object) -> os.stat_result:
        uid = uids.get(self.name, _UID)
        mode = modes.get(self.name, _PRIVATE_FILE)
        if stat.S_ISLNK(mode) and kwargs.get("follow_symlinks") is not False:
            mode = _PRIVATE_FILE
        return os.stat_result((mode, 0, 0, 0, uid, 0, 0, 0, 0, 0))

    return fake


class TransitiveToolboxTrustTest(unittest.TestCase):
    """Transitive module, subdirectory, symlink, and containment trust checks."""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.kit = _make_toolbox(Path(self._tmp.name) / "kit")

    def _reason(self, uids: dict[str, int], modes: dict[str, int]) -> str | None:
        fake = _stat_as(uids, modes)
        with mock.patch.object(Path, "stat", autospec=True, side_effect=fake):
            return apple_source.untrusted_reason(self.kit, _UID)

    def test_a_transitive_src_module_others_can_write_is_refused(self) -> None:
        src_dir = self.kit / "recently_added" / "src"
        src_dir.mkdir()
        (src_dir / "helper.py").write_bytes(b"")
        modes = {"helper.py": stat.S_IFREG | 0o664}
        self.assertEqual(self._reason({}, modes), "is writable by other users")

    def test_a_sibling_helper_dir_module_another_user_owns_is_refused(self) -> None:
        helper_src = self.kit / "bounded_run" / "src"
        helper_src.mkdir(parents=True)
        (helper_src / "drain.py").write_bytes(b"")
        uids = {"drain.py": _UID + 1}
        self.assertEqual(self._reason(uids, {}), "is not owned by the current user")

    def test_a_top_level_python_module_others_can_write_is_refused(self) -> None:
        (self.kit / "sitecustomize.py").write_bytes(b"")
        modes = {"sitecustomize.py": stat.S_IFREG | 0o666}
        self.assertEqual(self._reason({}, modes), "is writable by other users")

    def test_a_symlink_inside_the_toolbox_is_refused(self) -> None:
        src_dir = self.kit / "album_stats" / "src"
        src_dir.mkdir()
        (src_dir / "linked.py").write_bytes(b"")
        modes = {"linked.py": stat.S_IFLNK | 0o777}
        self.assertEqual(self._reason({}, modes), "uses a symlink")

    def test_a_symlink_toolbox_root_or_tool_folder_is_refused(self) -> None:
        with mock.patch.object(
            apple_source.os.path,
            "islink",
            side_effect=lambda p: Path(p).name == "kit",
        ):
            self.assertEqual(
                self._reason({}, {"kit": stat.S_IFLNK | 0o777}), "uses a symlink"
            )
        with mock.patch.object(
            apple_source.os.path,
            "islink",
            side_effect=lambda p: Path(p).name == "recently_added",
        ):
            self.assertEqual(
                self._reason({}, {"recently_added": stat.S_IFLNK | 0o777}),
                "uses a symlink",
            )

    def test_a_path_resolving_outside_the_toolbox_root_is_refused(self) -> None:
        real_resolve = Path.resolve
        outside = self.kit.parent / "escaped.py"

        def fake_resolve(path: Path, strict: bool = False) -> Path:
            if path.name == "album_stats.py":
                return outside
            return real_resolve(path, strict=strict)

        with mock.patch.object(
            Path, "resolve", autospec=True, side_effect=fake_resolve
        ):
            self.assertEqual(
                self._reason({}, {}), "resolves outside the toolbox folder"
            )

    def test_an_uninspectable_entry_is_refused(self) -> None:
        real_fake = _stat_as({}, {})

        def failing_stat(path: Path, **kwargs: object) -> os.stat_result:
            if path.name == "album_stats.py":
                raise OSError("gone")
            return real_fake(path, **kwargs)  # type: ignore[operator]

        with mock.patch.object(Path, "stat", autospec=True, side_effect=failing_stat):
            self.assertEqual(
                apple_source.untrusted_reason(self.kit, _UID), "cannot be inspected"
            )

    def test_an_unreadable_subdir_in_os_walk_is_refused(self) -> None:
        src_dir = self.kit / "recently_added" / "src"
        src_dir.mkdir()
        real_scandir = os.scandir

        def failing_scandir(path: os.PathLike[str] | str = ".") -> object:
            if Path(os.fspath(path)) == src_dir:
                raise PermissionError("cannot list subdirectory")
            return real_scandir(path)

        with mock.patch.object(apple_source.os, "scandir", side_effect=failing_scandir):
            self.assertEqual(self._reason({}, {}), "cannot be inspected")

    def test_an_iterdir_os_error_is_refused(self) -> None:
        with mock.patch.object(
            Path, "iterdir", side_effect=PermissionError("cannot list toolbox root")
        ):
            self.assertEqual(self._reason({}, {}), "cannot be inspected")

    def test_a_resolve_os_error_is_refused(self) -> None:
        real_resolve = Path.resolve

        def fail_root(path: Path, strict: bool = False) -> Path:
            if path == self.kit:
                raise OSError("cannot resolve root")
            return real_resolve(path, strict=strict)

        with mock.patch.object(Path, "resolve", autospec=True, side_effect=fail_root):
            self.assertEqual(self._reason({}, {}), "cannot be inspected")

        def fail_child(path: Path, strict: bool = False) -> Path:
            if path.name == "album_stats.py":
                raise OSError("cannot resolve entry")
            return real_resolve(path, strict=strict)

        with mock.patch.object(Path, "resolve", autospec=True, side_effect=fail_child):
            self.assertEqual(self._reason({}, {}), "cannot be inspected")

    @posix_filesystem_only
    def test_real_posix_symlink_escaping_toolbox_is_refused(self) -> None:
        outside = self.kit.parent / "evil.py"
        outside.write_bytes(b"")
        (self.kit / "recently_added" / "link.py").symlink_to(outside)
        self.assertEqual(
            apple_source.untrusted_reason(self.kit, None), "uses a symlink"
        )

    def test_syntax_and_os_errors_during_import_surface_only_type(self) -> None:
        import importlib

        for exc in (
            SyntaxError("bad syntax in /secret/path/mod.py"),
            OSError("cannot read /secret/path/mod.py"),
        ):
            with self.subTest(exc=type(exc).__name__):
                with (
                    mock.patch.object(importlib, "import_module", side_effect=exc),
                    self.assertRaises(apple_source.ToolboxNotFoundError) as raised,
                ):
                    apple_source.import_toolbox(self.kit)
                message = str(raised.exception)
                self.assertIn(f"did not import: {type(exc).__name__}", message)
                self.assertNotIn("/secret/path", message)


if __name__ == "__main__":
    unittest.main()
