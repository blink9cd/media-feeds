"""The albums of a music library: its non-hidden ``Artist/Album`` folders.

One walk, shared by every tool here that visits a library album by album, so they all
agree on what an album is. An album is a folder exactly two levels under the library
root, an artist folder and then an album folder, with any name starting with a dot
passed over at either level. Nothing deeper is an album of its own, so a multi-disc
album's ``Disc 1`` and ``Disc 2`` folders stay one album, and a file at either level
is never one.

`dropped_albums` answers the other question a tool asks: which albums a folder of unknown
depth holds, when a person hands it an album, an artist or a whole library.

A library module with no CLI. Callers put this folder on ``sys.path`` from the
repository root, the way every tool here reaches a library beside it.
Nothing here prints: an artist folder the walk cannot list is handed to the caller's
reporter by name, and the caller decides what to say.
"""

from __future__ import annotations

import errno
import os
import re
import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

#: Where a library is looked for when the caller names none; expanded at run time.
DEFAULT_LIBRARY = "~/Music/Albums"

#: What `album_dirs` calls with the NAME of each artist folder it could not list.
SkipReporter = Callable[[str], None]

#: How far below a library's root its albums are: an artist folder, then an album folder.
_ALBUM_DEPTH: Final = 2
#: A name starting with this is hidden, and passed over.
_HIDDEN_PREFIX: Final = "."
#: The word for a disc and its number, as disc folders are named: `Disc 1`, `CD2`,
#: `disk-03`, `Disc Two`. The bounds keep `Discovery` and `Disco 2000` out.
_DISC_WORDS: Final = (
    r"(?:disc|disk|cd)[\s._#-]*"
    r"(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\b"
)
#: A name holding a disc number anywhere (`Songs (Disc One)`): a disc if its siblings are.
_NAMES_A_DISC: Final = re.compile(rf"\b{_DISC_WORDS}", re.IGNORECASE)


def ignore_skipped(name: str) -> None:
    """The default reporter, for a caller that wants no report of skipped folders."""


def album_dirs(
    library_root: Path, on_skip: SkipReporter = ignore_skipped
) -> list[Path]:
    """Every ``Artist/Album`` directory under *library_root*, dot-folders and symlinks excluded.

    Sorted by artist folder, then album folder, so every caller walks one order.
    Symlinked artist and album entries are skipped so aliases cannot escape
    *library_root* or duplicate albums. An artist folder that cannot be listed (any
    ``OSError``, such as missing read permission or a folder removed mid-walk) is
    reported to *on_skip* by NAME and passed over, so one unreadable folder costs the
    walk one entry rather than the whole library. By name only: the exception's own text
    carries the whole path. The root's own listing is not caught: a root that cannot be
    listed raises as `Path.iterdir` raises, and the caller names it.
    """
    albums: list[Path] = []
    for artist in _visible_folders(library_root):
        try:
            albums.extend(_visible_folders(artist))
        except OSError:
            on_skip(artist.name)
    return albums


def dropped_albums(
    folder: Path,
    track_suffixes: Sequence[str],
    library_root: Path | None = None,
    on_skip: SkipReporter = ignore_skipped,
) -> list[Path]:
    """The albums *folder* stands for: itself, an artist's, or a whole library's.

    Inside *library_root* (`DEFAULT_LIBRARY` when None) depth decides, as `album_dirs`
    does: the root gives every album, an artist folder its own, and anything deeper is
    one album. Elsewhere what the folder holds decides (`_albums_by_contents`). A track
    is a visible file whose name ends, in any case, with one of *track_suffixes*
    (lowercase, with the dot). An album found inside *folder* is listed only when it
    holds a track at some depth.

    Hidden and linked folders are passed over. A folder inside that cannot be listed is
    reported to *on_skip* by name; *folder* itself raises, as `Path.iterdir` does.
    """
    suffixes = tuple(track_suffixes)
    root = library_root or Path(DEFAULT_LIBRARY).expanduser()
    depth = _depth_below(root, folder)
    if depth is None:
        return _albums_by_contents(folder, suffixes, root, _ALBUM_DEPTH, on_skip)
    if depth >= _ALBUM_DEPTH:
        return [folder]
    found = album_dirs(folder, on_skip) if depth == 0 else _visible_folders(folder)
    albums = [album for album in found if _holds_track(album, suffixes, on_skip)]
    if not albums and depth and _has_own_track(folder, suffixes):
        # An artist folder with no album folders, only loose tracks: run it as it is.
        return [folder]
    return albums


def _albums_by_contents(
    folder: Path,
    suffixes: tuple[str, ...],
    root: Path,
    levels: int,
    on_skip: SkipReporter,
) -> list[Path]:
    """*folder*'s albums, read from what it holds, at most *levels* folders down.

    A folder holding a track of its own, or whose folders are discs, is one album. Else
    each folder inside is read the same way. The last level is an album whenever a track
    is anywhere under it, however its disc folders are named.

    The library *root*, met on the way down, is read by depth instead. A folder holding it
    is never an album, whatever lies beside it, or one job would run the whole library;
    past the last level only the way to the library is followed.
    """
    if _depth_below(root, folder) == 0:
        return dropped_albums(folder, suffixes, root, on_skip)
    children = _visible_folders(folder)
    if _depth_below(folder, root) is not None:
        if levels <= 0:
            children = [c for c in children if _depth_below(c, root) is not None]
    elif _has_own_track(folder, suffixes):
        return [folder]
    elif levels <= 0:
        return [folder] if _holds_track(folder, suffixes, on_skip) else []
    elif _are_discs([c.name for c in children if _holds_track(c, suffixes)]):
        return [folder]
    albums: list[Path] = []
    for child in children:
        try:
            albums += _albums_by_contents(child, suffixes, root, levels - 1, on_skip)
        except OSError:
            on_skip(child.name)
    return albums


def _are_discs(names: Sequence[str]) -> bool:
    """Whether the folders *names*, each holding a track, are the discs of one album.

    Every name must hold a disc number: an artist may own one album called
    `Rarities (Disc Two)` among many, and one loose `Disc 1` must not make a whole shelf
    one album.
    """
    return bool(names) and all(_NAMES_A_DISC.search(name) for name in names)


def _depth_below(root: Path, folder: Path) -> int | None:
    """How many folders *folder* is below *root*; 0 is *root*, None is outside it.

    Compared by file identity, never by the paths' text, so a link to the library or a
    path typed in another case is still inside it.
    """
    real = Path(os.path.realpath(folder))
    for depth, ancestor in enumerate((real, *real.parents)):
        try:
            if os.path.samefile(ancestor, root):
                return depth
        except OSError:
            # The library, or the folder, is gone: nothing can be placed by it.
            return None
    return None


#: Windows reparse-tag bit marking name surrogates (symlinks, junctions, mount points).
_REPARSE_NAME_SURROGATE: Final = 0x20000000


def _is_real_dir(entry: Path) -> bool:
    """Whether *entry* is a real folder, not a symlink or Windows junction/surrogate."""
    try:
        info = os.lstat(entry)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_reparse_tag", 0) & _REPARSE_NAME_SURROGATE
    ):
        return False
    return stat.S_ISDIR(info.st_mode)


def _visible_folders(folder: Path) -> list[Path]:
    """The folders directly inside *folder*, sorted, hidden and linked ones left out."""
    return [entry for entry in _visible_entries(folder) if _is_real_dir(entry)]


def _visible_entries(folder: Path) -> list[Path]:
    """What is directly inside *folder*, sorted, hidden names left out.

    Raises PermissionError for a folder that lists its names but lets none be reached
    (mode 0444): asking what each one is would answer "neither file nor folder", and the
    folder would pass for an empty one.
    """
    entries = sorted(folder.iterdir())
    if not os.access(folder, os.X_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(folder))
    return [entry for entry in entries if not entry.name.startswith(_HIDDEN_PREFIX)]


def _has_own_track(folder: Path, suffixes: tuple[str, ...]) -> bool:
    """Whether a track lies directly inside *folder*."""
    return any(
        # os.path.isfile, unlike Path.is_file before Python 3.14, never raises.
        entry.name.lower().endswith(suffixes) and os.path.isfile(entry)
        for entry in _visible_entries(folder)
    )


def _holds_track(
    folder: Path, suffixes: tuple[str, ...], on_skip: SkipReporter = ignore_skipped
) -> bool:
    """Whether a track lies at any depth under *folder*; unlistable folders are reported.

    A loop, not recursion, so no depth of folders can run out of stack.
    """
    waiting = [folder]
    while waiting:
        current = waiting.pop()
        try:
            if _has_own_track(current, suffixes):
                return True
            waiting += reversed(_visible_folders(current))
        except OSError:
            on_skip(current.name)
    return False
