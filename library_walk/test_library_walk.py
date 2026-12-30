"""Tests for library_walk: a library's Artist/Album folders, and a dropped folder's albums.

Every test builds its own tree in a temporary directory, so nothing here reads a real
music library or depends on this machine having one.
"""

from __future__ import annotations

import contextlib
import inspect
import os
import random
import re
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import library_walk


def _mode_000_locks_a_folder() -> bool:
    """True when ``chmod(0)`` stops this process listing a folder.

    Root can list a mode-000 folder, and on Windows ``chmod`` sets only the read-only
    attribute, which never stops a listing. Probed rather than
    inferred from the platform, so the real-permission tests run wherever they can.
    """
    with TemporaryDirectory() as tmp:
        folder = Path(tmp) / "probe"
        folder.mkdir()
        folder.chmod(0)
        try:
            list(folder.iterdir())
        except PermissionError:
            return True
        finally:
            folder.chmod(0o755)
    return False


_MODE_000_LOCKS = _mode_000_locks_a_folder()
_NO_LOCK = "a mode-000 folder can still be listed here (root, or Windows)"


class AlbumDirsTest(unittest.TestCase):
    """`album_dirs` lists exactly the non-hidden folders two levels down, sorted."""

    def setUp(self) -> None:
        """Give each test an empty library folder of its own."""
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def _album(self, *parts: str) -> Path:
        """Create the folder *parts* under the library and return it."""
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True)
        return path

    def _names(self) -> list[str]:
        """The walk's albums as ``Artist/Album`` strings."""
        return [
            path.relative_to(self.root).as_posix()
            for path in library_walk.album_dirs(self.root)
        ]

    def test_an_empty_library_has_no_albums(self) -> None:
        self.assertEqual(library_walk.album_dirs(self.root), [])

    def test_albums_are_listed_by_artist_then_album(self) -> None:
        self._album("B Artist", "Second")
        self._album("A Artist", "Zed")
        self._album("A Artist", "Alpha")
        self.assertEqual(
            self._names(), ["A Artist/Alpha", "A Artist/Zed", "B Artist/Second"]
        )

    def test_hidden_artist_and_album_folders_are_passed_over(self) -> None:
        self._album(".Trash", "Gone")
        self._album("Artist", ".album_lyrics")
        self._album("Artist", ".lyricsmith")
        self._album("Artist", "Kept")
        self.assertEqual(self._names(), ["Artist/Kept"])

    def test_files_at_the_wrong_depth_are_not_albums(self) -> None:
        (self.root / "stray.mp3").write_bytes(b"")
        artist = self.root / "Artist"
        artist.mkdir()
        (artist / "loose.mp3").write_bytes(b"")
        self._album("Artist", "Record")
        self.assertEqual(self._names(), ["Artist/Record"])

    def test_a_multi_disc_album_is_one_album_not_one_per_disc(self) -> None:
        self._album("Artist", "Double", "Disc 1")
        self._album("Artist", "Double", "Disc 2")
        self.assertEqual(self._names(), ["Artist/Double"])

    @unittest.skipUnless(_MODE_000_LOCKS, _NO_LOCK)
    def test_an_unreadable_artist_folder_is_reported_by_name_and_passed_over(
        self,
    ) -> None:
        locked = self._album("Locked")
        self._album("Readable", "Record")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        skipped: list[str] = []
        found = library_walk.album_dirs(self.root, skipped.append)
        self.assertEqual(skipped, ["Locked"])
        self.assertEqual([path.name for path in found], ["Record"])

    @unittest.skipUnless(_MODE_000_LOCKS, _NO_LOCK)
    def test_an_unreadable_artist_folder_is_silent_without_a_reporter(self) -> None:
        locked = self._album("Locked")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        self.assertEqual(library_walk.album_dirs(self.root), [])

    def test_a_listing_refused_by_permission_is_reported_and_passed_over(self) -> None:
        # The portable twin of the mode-000 test: the refusal is raised directly, so the
        # skip path is proven on a host where chmod cannot lock a folder.
        self._album("Locked")
        self._album("Readable", "Record")
        real_iterdir = Path.iterdir

        def refuse_locked(path: Path) -> Iterator[Path]:
            if path.name == "Locked":
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        skipped: list[str] = []
        with mock.patch.object(Path, "iterdir", refuse_locked):
            found = library_walk.album_dirs(self.root, skipped.append)
        self.assertEqual(skipped, ["Locked"])
        self.assertEqual([path.name for path in found], ["Record"])

    def test_symlinked_artist_and_album_folders_are_passed_over(self) -> None:
        """P6-41: symlinks must not escape library_root or duplicate albums."""
        self._album("Real Artist", "Real Album")
        outside = Path(self.enterContext(TemporaryDirectory()))
        outside_album = outside / "Escaped Album"
        outside_album.mkdir()
        (self.root / "Linked Artist").symlink_to(outside)
        (self.root / "Real Artist" / "Linked Album").symlink_to(outside_album)
        self.assertEqual(self._names(), ["Real Artist/Real Album"])

    def test_non_permission_oserror_on_artist_listing_is_reported_and_passed_over(
        self,
    ) -> None:
        """P6-41: any OSError during artist.iterdir() reports artist.name and continues."""
        self._album("Vanished")
        self._album("Readable", "Record")
        real_iterdir = Path.iterdir

        def vanish_artist(path: Path) -> Iterator[Path]:
            if path.name == "Vanished":
                raise FileNotFoundError(2, "No such file or directory", str(path))
            return real_iterdir(path)

        skipped: list[str] = []
        with mock.patch.object(Path, "iterdir", vanish_artist):
            found = library_walk.album_dirs(self.root, skipped.append)
        self.assertEqual(skipped, ["Vanished"])
        self.assertEqual([path.name for path in found], ["Record"])

    def test_the_default_library_is_the_music_albums_folder_under_home(self) -> None:
        self.assertEqual(library_walk.DEFAULT_LIBRARY, "~/Music/Albums")


_MP3 = (".mp3",)


@contextlib.contextmanager
def _recursion_room(frames: int) -> Iterator[None]:
    """Leave only *frames* more calls of depth, so a walk that recurses fails."""
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack(0)) + frames)
    try:
        yield
    finally:
        sys.setrecursionlimit(limit)


class DropCase(unittest.TestCase):
    """A library folder and a folder outside it, both under one temporary folder."""

    def setUp(self) -> None:
        """Make an empty library, and an empty place that is no part of it."""
        base = Path(self.enterContext(TemporaryDirectory()))
        self.library = base / "Library"
        self.outside = base / "Downloads"
        self.library.mkdir()
        self.outside.mkdir()

    def track(self, *parts: str, root: Path | None = None) -> Path:
        """Create an empty track at *parts* under *root* (outside by default); its folder."""
        path = (root or self.outside).joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
        return path.parent

    def dropped(self, folder: Path, skipped: list[str] | None = None) -> list[str]:
        """What dropping *folder* gives, each album relative to *folder*'s parent."""
        report = library_walk.ignore_skipped if skipped is None else skipped.append
        albums = library_walk.dropped_albums(folder, _MP3, self.library, report)
        return [album.relative_to(folder.parent).as_posix() for album in albums]


class DropInsideTheLibraryTest(DropCase):
    """Inside the library, depth alone says what a dropped folder is."""

    def test_the_library_gives_every_album_of_every_artist(self) -> None:
        for parts in (("B", "Two"), ("A", "Zed"), ("A", "One")):
            self.track(*parts, "1.mp3", root=self.library)
        self.assertEqual(
            self.dropped(self.library),
            ["Library/A/One", "Library/A/Zed", "Library/B/Two"],
        )

    def test_an_artist_gives_its_albums_and_not_its_stray_track(self) -> None:
        self.track("Artist", "One", "1.mp3", root=self.library)
        self.track("Artist", "Two", "1.mp3", root=self.library)
        artist = self.track("Artist", "stray.mp3", root=self.library)
        self.assertEqual(self.dropped(artist), ["Artist/One", "Artist/Two"])

    def test_an_artist_holding_only_loose_tracks_stays_one_job(self) -> None:
        artist = self.track("Artist", "loose.mp3", root=self.library)
        self.assertEqual(self.dropped(artist), ["Artist"])

    def test_an_album_of_oddly_named_discs_stays_one_job(self) -> None:
        for season in ("Autumn", "Winter"):
            self.track("Artist", "Seasons", season, "1.mp3", root=self.library)
        artist = self.library / "Artist"
        self.assertEqual(self.dropped(artist / "Seasons"), ["Seasons"])
        self.assertEqual(self.dropped(artist), ["Artist/Seasons"])
        self.assertEqual(self.dropped(self.library), ["Library/Artist/Seasons"])

    def test_a_folder_inside_an_album_stays_one_job(self) -> None:
        disc = self.track("Artist", "Album", "Disc 1", "1.mp3", root=self.library)
        self.assertEqual(self.dropped(disc), ["Disc 1"])

    def test_an_album_folder_is_one_job_even_with_no_track(self) -> None:
        album = self.library / "Artist" / "Album"
        album.mkdir(parents=True)
        self.assertEqual(self.dropped(album), ["Album"])

    def test_an_album_with_no_track_is_left_out_of_its_artist(self) -> None:
        artist = self.track("Artist", "Scans", "front.jpg", root=self.library).parent
        self.track("Artist", "Album", "1.mp3", root=self.library)
        self.assertEqual(self.dropped(artist), ["Artist/Album"])

    def test_an_alias_of_the_library_is_the_library(self) -> None:
        self.track("Artist", "Album", "1.mp3", root=self.library)
        alias = self.outside / "Alias"
        alias.symlink_to(self.library)
        self.assertEqual(self.dropped(alias), ["Alias/Artist/Album"])

    def test_the_folder_holding_the_library_gives_the_librarys_albums(self) -> None:
        for season in ("Autumn", "Winter"):
            self.track("Artist", "Seasons", season, "1.mp3", root=self.library)
        base = self.library.parent
        self.assertEqual(self.dropped(base), [f"{base.name}/Library/Artist/Seasons"])

    def test_a_folder_holding_the_library_is_never_one_album(self) -> None:
        self.track("Artist", "Album", "1.mp3", root=self.library)
        base = self.library.parent
        self.track("loose.mp3", root=base)
        self.track("Disc 1", "1.mp3", root=base)
        self.assertEqual(
            self.dropped(base),
            [f"{base.name}/Disc 1", f"{base.name}/Library/Artist/Album"],
        )

    def test_the_library_is_found_however_deep_it_lies(self) -> None:
        drive = self.outside
        self.library = drive / "Media" / "Music" / "Mine" / "Albums"
        self.track("Artist", "Album", "1.mp3", root=self.library)
        self.track("Media", "Music", "Other", "Mix", "1.mp3")
        self.assertEqual(
            self.dropped(drive),
            ["Downloads/Media/Music/Mine/Albums/Artist/Album"],
        )

    def test_no_library_named_means_the_default_one(self) -> None:
        artist = self.track("Artist", "Seasons", "Autumn", "1.mp3", root=self.library)
        with mock.patch.object(library_walk, "DEFAULT_LIBRARY", str(self.library)):
            found = library_walk.dropped_albums(artist.parent.parent, _MP3)
        self.assertEqual([path.name for path in found], ["Seasons"])


class DropElsewhereTest(DropCase):
    """Outside the library, what a folder holds says what it is."""

    def test_a_folder_holding_tracks_is_one_album(self) -> None:
        album = self.track("Album", "1.mp3")
        self.track("Album", "Bonus", "2.mp3")
        self.assertEqual(self.dropped(album), ["Album"])

    def test_a_folder_of_disc_folders_is_one_album(self) -> None:
        for first, second in (
            ("Disc 1", "Disc 2"),
            ("CD1", "CD2"),
            ("disk-01", "disk-02"),
            ("(Disc 1) Songs", "(Disc 2) Rarities"),
            ("Songs (Disc One)", "Rarities (Disc Two)"),
        ):
            with self.subTest(discs=(first, second)):
                name = f"Album {first}"
                self.track(name, first, "1.mp3")
                self.track(name, second, "1.mp3")
                self.assertEqual(self.dropped(self.outside / name), [name])

    def test_one_disc_folder_does_not_merge_what_is_beside_it(self) -> None:
        self.track("Shelf", "Disc 1", "1.mp3")
        self.track("Shelf", "Artist", "One", "1.mp3")
        self.track("Shelf", "Artist", "Two", "1.mp3")
        self.assertEqual(
            self.dropped(self.outside / "Shelf"),
            ["Shelf/Artist/One", "Shelf/Artist/Two", "Shelf/Disc 1"],
        )

    def test_very_deep_folders_are_searched_without_recursing(self) -> None:
        deepest = self.outside / "Album"
        deepest.mkdir()
        for _ in range(200):
            deepest /= "d"
            deepest.mkdir()
        (deepest / "1.mp3").write_bytes(b"")
        with _recursion_room(60):
            found = self.dropped(self.outside / "Album")
        self.assertEqual(found, ["Album/d/d"])

    def test_words_that_only_look_like_a_disc_are_albums(self) -> None:
        for name in ("Discovery", "Abcd 1", "Disco 2000"):
            self.track("Artist", name, "1.mp3")
        self.assertEqual(
            self.dropped(self.outside / "Artist"),
            ["Artist/Abcd 1", "Artist/Disco 2000", "Artist/Discovery"],
        )

    def test_an_artist_and_a_library_give_their_albums(self) -> None:
        self.track("Shelf", "Artist", "One", "1.mp3")
        self.track("Shelf", "Artist", "Two", "Disc 1", "1.mp3")
        self.track("Shelf", "Artist", "Two", "Disc 2", "1.mp3")
        shelf = self.outside / "Shelf"
        self.assertEqual(self.dropped(shelf / "Artist"), ["Artist/One", "Artist/Two"])
        self.assertEqual(self.dropped(shelf), ["Shelf/Artist/One", "Shelf/Artist/Two"])

    def test_the_second_level_is_an_album_however_its_discs_are_named(self) -> None:
        for season in ("Autumn", "Winter"):
            self.track("Shelf", "Artist", "Seasons", season, "1.mp3")
        self.assertEqual(self.dropped(self.outside / "Shelf"), ["Shelf/Artist/Seasons"])

    def test_nothing_playable_gives_nothing(self) -> None:
        folder = self.track("Papers", "Deep", "Down", "notes.txt").parent.parent
        self.track("Papers", ".hidden", "1.mp3")
        self.track("Papers", ".2.mp3")
        (folder / "folder.mp3").mkdir()
        self.assertEqual(self.dropped(folder), [])

    def test_linked_folders_are_never_entered(self) -> None:
        album = self.track("Artist", "Album", "1.mp3")
        elsewhere = self.track("Elsewhere", "2.mp3")
        (album.parent / "Linked").symlink_to(elsewhere)
        self.assertEqual(self.dropped(album.parent), ["Artist/Album"])

    def test_a_library_that_is_gone_decides_nothing(self) -> None:
        self.library.rmdir()
        artist = self.track("Artist", "Album", "1.mp3").parent
        self.assertEqual(self.dropped(artist), ["Artist/Album"])


class DropUnreadableTest(DropCase):
    """A folder that cannot be listed: the dropped one raises, one inside is reported."""

    def refusing(self, *names: str) -> None:
        """Make every listing of a folder with one of *names* fail."""
        real_iterdir = Path.iterdir

        def iterdir(path: Path) -> Iterator[Path]:
            if path.name in names:
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        self.enterContext(mock.patch.object(Path, "iterdir", iterdir))

    def test_the_dropped_folder_raises_wherever_it_is(self) -> None:
        artist = self.track("Artist", "Album", "1.mp3", root=self.library).parent
        other = self.track("Other", "1.mp3")
        self.refusing("Artist", "Other", "Library")
        for folder in (artist, other, self.library):
            with self.subTest(folder=folder.name), self.assertRaises(PermissionError):
                self.dropped(folder)

    def test_an_unreadable_folder_inside_is_reported_and_passed_over(self) -> None:
        for root in (self.outside, self.library):
            with self.subTest(root=root.name):
                self.track("Artist", "Good", "1.mp3", root=root)
                self.track("Artist", "Locked", "1.mp3", root=root)
        self.refusing("Locked")
        for root in (self.outside, self.library):
            with self.subTest(root=root.name):
                skipped: list[str] = []
                self.assertEqual(
                    self.dropped(root / "Artist", skipped), ["Artist/Good"]
                )
                self.assertEqual(skipped, ["Locked"])

    def test_a_folder_that_lists_but_cannot_be_entered_is_reported(self) -> None:
        artist = self.track("Artist", "Good", "1.mp3").parent
        half = self.track("Artist", "Half", "1.mp3")
        real_access = os.access

        def access(path: Path, mode: int) -> bool:
            return path != half and real_access(path, mode)

        self.enterContext(mock.patch.object(os, "access", access))
        skipped: list[str] = []
        self.assertEqual(self.dropped(artist, skipped), ["Artist/Good"])
        self.assertEqual(skipped, ["Half"])
        with self.assertRaises(PermissionError):
            self.dropped(half)


class DropPropertyTest(DropCase):
    """Over many random trees: the rules that hold whatever was dropped.

    Seeded, so every run builds the same trees, and plain ``random``, so a project that
    carries this library needs no property-testing package.
    """

    _NAMES = ("Disc 1", "Disc 2", "CD 3", "Album", "Bonus", "Scans", ".hidden")
    _TREES = 150

    def _grow(self, folder: Path, chance: random.Random, levels: int) -> None:
        """Fill *folder* with random tracks, folders and links, *levels* deep."""
        folder.mkdir()
        if chance.random() < 0.4:
            (folder / "1.mp3").write_bytes(b"")
        if chance.random() < 0.2:
            (folder / "Link").symlink_to(self.escape)
        if levels:
            for name in chance.sample(self._NAMES, chance.randrange(4)):
                self._grow(folder / name, chance, levels - 1)

    def test_the_rules_hold_on_random_trees(self) -> None:
        self.escape = self.track("Escape", "escaped.mp3")
        chance = random.Random(322)
        for number in range(self._TREES):
            for root in (self.outside, self.library):
                top = root / f"Tree {number}"
                self._grow(top, chance, levels=4)
                with self.subTest(tree=number, root=root.name):
                    self._check(top)

    def _check(self, top: Path) -> None:
        """Every rule, for the one dropped folder *top*."""
        found = library_walk.dropped_albums(top, _MP3, self.library)
        again = library_walk.dropped_albums(top, _MP3, self.library)
        self.assertEqual(found, again)
        self.assertEqual(found, sorted(set(found)))
        for album in found:
            inside = album.relative_to(top)
            self.assertLessEqual(len(inside.parts), 2)
            self.assertNotIn("Link", inside.parts)
            self.assertNotIn(".hidden", inside.parts)
            # No album holds another, so no track is ever run twice.
            self.assertFalse(any(other in album.parents for other in found))
            if top.parent == self.outside and re.match(r"Disc|CD", album.name):
                # A disc folder is an album only beside something that is not a disc.
                self.assertTrue(album == top or self._beside_no_disc(album))
        if top.parent == self.outside and (top / "1.mp3").exists():
            self.assertEqual(found, [top])

    @staticmethod
    def _beside_no_disc(album: Path) -> bool:
        """Whether a folder beside *album* holds a track and is named like no disc."""
        return any(
            not re.match(r"Disc|CD|\.|Link", beside.name) and any(beside.rglob("*.mp3"))
            for beside in album.parent.iterdir()
            if beside.is_dir()
        )

    def test_windows_junction_surrogate_and_oserror_skipped(self) -> None:
        folder = self.library / "Band" / "Rec"
        folder.mkdir(parents=True)
        fake = mock.Mock(st_mode=0o040755, st_reparse_tag=0xA0000003)
        with mock.patch.object(library_walk.os, "lstat", return_value=fake):
            self.assertFalse(library_walk._is_real_dir(folder))
        with mock.patch.object(library_walk.os, "lstat", side_effect=OSError("gone")):
            self.assertFalse(library_walk._is_real_dir(folder))


if __name__ == "__main__":
    unittest.main()
