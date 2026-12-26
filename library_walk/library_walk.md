# library_walk

The albums of a music library, found the one way every tool here finds them: the
non-hidden `Artist/Album` folders under the library root. A library module with no CLI
of its own, shared rather than private to `album_scan`'s folder scan because more than
one tool visits a library album by album.

## What counts as an album

`album_dirs(library_root, on_skip)` returns every folder exactly two levels under the
root, an artist folder and then an album folder, sorted by artist and then by album:

- A folder whose name starts with a dot is passed over at either level, so a run folder
  such as `.lyricsmith`, the older `.album_lyrics`, or a system folder is never taken
  for an artist or an album.
- Nothing deeper is an album of its own. A multi-disc album keeps its `Disc 1` and
  `Disc 2` folders inside one album folder, and the walk names that album once.
- Symlinked artist and album folders are passed over rather than followed, so an alias
  cannot escape the library root or cause the same album to be visited twice.
- A file at either level is never an album.

`DEFAULT_LIBRARY` is the library a tool reads when it is given none, `~/Music/Albums`,
expanded by the caller at run time.

## What a folder of unknown depth holds

`dropped_albums(folder, track_suffixes, library_root, on_skip)` answers for a folder a
person picks, which may be an album, an artist or a whole library. It returns the albums to
visit, `folder` itself when it is one.

**Inside the library, depth decides**, by the rule above: the root gives every album, an
artist folder its own albums, and anything deeper is one album. No name or content is
read, so an album whose discs are called `Autumn` and `Winter` stays one, and a stray track
beside an artist's albums does not merge them. `library_root` is `DEFAULT_LIBRARY` when it
is None. Being inside is judged by file identity, not by the path's text, so a link to the
library or a path in another case still counts.

**Elsewhere, what the folder holds decides**, at most two levels down:

- A folder with a track of its own is one album, whatever else it holds.
- A folder whose folders are discs is one album: every folder in it that holds a track has
  a disc number in its name (`Disc 1`, `CD2`, `Songs (Disc One)`).
- Any other folder is read through, and each folder inside is judged the same way.
- The second level down is an album whenever a track lies anywhere under it.

A track is a visible file whose name ends, in any case, with one of `track_suffixes`. An
album found inside the dropped folder is listed only when it holds a track, so a tool that reads
one format is not handed an album in another.

**A folder that holds the library is never one album**, even with a stray track beside it:
the library in it is read by depth, however far down it lies, and the stray track is left
out. One job would otherwise run every album at once. Past the second level down, only the
way to the library is followed, and any other folder there is left out without a report.

**Known limits, all outside the library**, where nothing in the folder tells the cases
apart:

- An album with a folder of tracks that carries no disc number (`Autumn` and `Winter`, or
  `Bonus` beside `Disc 1`) reads as an artist, and each of those folders as an album.
- An artist folder with a stray track in it reads as one album.
- A folder one level above another library (a backup's parent, say) puts each artist at the
  second level, so each artist reads as one album. Drop the library folder itself.

## Why one shared walk

More than one tool visits a library album by album. Were each to keep its own walk, two would
drift: one might start splitting multi-disc albums or entering hidden folders while the
other did not, and the albums one tool reports would stop matching the albums the other
visits. One module keeps a single answer.

Any-depth discovery, treating every folder that holds an MP3 as an album, was rejected
for the same multi-disc reason: it would split one album into one per disc.

## An artist folder that cannot be listed

An artist folder that raises an `OSError` when listed (such as missing read permission
or a folder removed mid-walk) is reported to `on_skip` by its NAME and passed over, so
one unreadable folder costs the walk one artist rather than the whole library. The name
alone, never the path: the error's own text carries the full path, and a tool here may
print what it is handed. The default `on_skip`, `ignore_skipped`, reports nothing.

The root's own listing is not caught. A root that cannot be listed raises as
`Path.iterdir` raises, and the caller decides how to name it: a caller may name the
root by its final component only, for the reason above.

## Tests

`test_library_walk.py` builds every library in a temporary folder: the sort order, the
hidden folders at both levels, symlinked artist and album folders, files at the wrong
depth, a multi-disc album, and unreadable or vanished artist folders, with and without a
reporter. For a folder of unknown depth it covers each rule above, then checks the ones that
must always hold (no album inside another, no disc or linked folder taken as an album, one
order) over seeded random trees. The unreadable-folder tests skip under root, which can list a folder of mode
000.
