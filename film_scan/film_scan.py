"""Fetch a member's Letterboxd diary and write the site's film record: the CLI entry point.

The parsing (separating diary entries from list items, ranking and slicing to the
newest `--count` films, and resolving each chosen film's director and poster through
injected lookups) lives in the private sibling `src/film_parse.py`, and the TMDB
poster lookup itself in `src/tmdb_poster.py`. This module owns only what a CLI needs:
building the feed URL, fetching or reading the feed body, choosing the poster lookup
(TMDB with the token from `FILM_SCAN_TMDB_TOKEN`, or none), calling
`film_parse.newest_films`, writing the records, reporting how many films were left
without a poster, and printing a one-line confirmation. Every `film_parse` name
this file's own code does not otherwise need is re-exported below anyway, because
`tests/` drives them as `film_scan.<name>`.

No card rendering lives here: the consumer reads and renders the records this tool
writes, and this tool writes records and nothing else.
"""

from __future__ import annotations

import argparse
import http.client
import os
import sys
import urllib.error
import urllib.parse
from collections.abc import Sequence
from pathlib import Path

# Put the vendored libraries (stdio_utf8, help_formatter, bounded_fetch) and the
# sibling tool folders (feed_read, wikidata_director) on sys.path from this
# repository's root, the folder above this file's own. One fixed candidate per name,
# deliberately: a search up the ancestors would also take any same-named folder above
# the checkout and put it ahead of the standard library, where a module planted in it
# would be imported in place of the real one (stdio_utf8/tests/test_bootstrap.py
# plants such a folder).
sys.path += [
    str(Path(__file__).resolve().parents[1] / name)
    for name in (
        "stdio_utf8",
        "help_formatter",
        "bounded_fetch",
        "feed_read",
        "wikidata_director",
    )
]

import feed_read
import help_formatter
import stdio_utf8
from wikidata_director import (
    directors_for,
)

# The private sibling module, reachable only through this primary script, which is
# why the insert targets this file's own directory rather than the repository root
# like the bootstrap above.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

# Used by this file's own code: DirectorLookup, PosterLookup, _no_director,
# _no_poster, and newest_films (main's seams), FilmRecord (the record type this tool
# writes, re-exported so a caller can name it without reaching into src/), and
# tmdb_poster_lookup (the live poster lookup). diary_entries, LETTERBOXD_NS, _rating,
# _record, _tmdb_id, poster_from_movie_json, poster_url_or_none, tmdb_movie_url, and
# TMDB_IMAGE_BASE are used only by `tests/`, driven as `film_scan.<name>`.
from film_parse import (  # noqa: F401 - re-exports
    LETTERBOXD_NS,
    DirectorLookup,
    FilmRecord,
    PosterLookup,
    _no_director,
    _no_poster,
    _rating,
    _record,
    _tmdb_id,
    diary_entries,
    newest_films,
)
from tmdb_poster import (  # noqa: F401 - re-exports
    TMDB_IMAGE_BASE,
    poster_from_movie_json,
    poster_url_or_none,
    tmdb_movie_url,
    tmdb_poster_lookup,
)

#: The public diary feed. No key, no account, no API: verified 2026-08-31.
FEED_TEMPLATE = "https://letterboxd.com/{username}/rss/"

_DEFAULT_OUTPUT = "src/data/films.json"

#: Read when `--username` is absent, so the username, a personal identifier, never
#: has to appear in a shell history or a scheduled command line. The name is the one
#: tests/test_live_feed.py already reads, so one environment serves the refresh and
#: the live suite alike.
USERNAME_ENV = "FILM_SCAN_USERNAME"

#: The TMDB API read token (v4), sent only as an `Authorization: Bearer` header on
#: TMDB's movie-details requests. Read from the environment (`FILM_SCAN_TMDB_TOKEN`) or,
#: when unset, from `film_scan.tmdb_token` in the shared config file (mode `0600`), never
#: from a command-line option; no message, log line, or record ever carries its value.
#: Unset or empty in both: no posters.
TMDB_TOKEN_ENV = "FILM_SCAN_TMDB_TOKEN"

_EXIT_OK = 0
_EXIT_NO_FILM = 1
_EXIT_BAD_INPUT = 2


def feed_url(username: str) -> str:
    """The RSS URL for a member's diary.

    The username is a runtime argument with no default, and is never written into the
    record, this repository's docs, or a commit message: it identifies the account
    holder, and no keyword scanner would flag a bare username, so it is kept out by
    construction. Percent-encoded so a value containing `/` or `?` cannot reshape the URL.
    """
    return FEED_TEMPLATE.format(username=urllib.parse.quote(username, safe=""))


def build_parser() -> argparse.ArgumentParser:
    """The CLI. Every argument is a named option, and every default is shown."""
    parser = argparse.ArgumentParser(
        description=(
            "Fetch a member's Letterboxd diary and write the site's film record."
        ),
        # The shared formatter, not argparse's stock one. Below CPython 3.13 the stock
        # formatter stamps a misleading "(default: None)" on a required option, and this
        # project's floor is 3.12 (pyproject.toml's [project].requires-python). This one
        # also hides the default of an option left unset, whose help says what leaving
        # it out means.
        formatter_class=help_formatter.UnsetHidingFormatter,
        epilog=(
            "Prerequisites: a public Letterboxd profile with diary entries (no "
            "account or key needed for the feed) and, for posters, a TMDB API "
            f"read token in {TMDB_TOKEN_ENV} (unset: every film is recorded with "
            "no poster). Run by hand whenever the record should refresh; never as "
            "a build step or at page-view time. Network cost: one feed fetch, one "
            "TMDB API call per film recorded, plus about three Wikidata calls per "
            "film recorded. --no-director skips the Wikidata lookups and is the "
            "lever for a fast refresh. --feed-file skips the feed fetch and the "
            "TMDB calls too, for a fully offline run (how samples/ is "
            "regenerated).\n\n"
            "Run order: run this tool (writes --output), review the written "
            "record(s), then commit them. There is no separate render/paste step; "
            "the page reads the record(s) directly in the browser.\n\n"
            "Exit codes: 0 wrote the record(s) - 1 no diary entries in the feed "
            "(every item was a list, or the feed was empty) - 2 the feed could "
            "not be read (a network failure, an unreadable --feed-file, or a "
            "feed that is not parseable XML) - 3 the server answered that the "
            "feed is gone (HTTP 404 or 410), which a retry will not change."
        ),
    )
    parser.add_argument(
        "--username",
        default=None,
        help=(
            "Letterboxd username whose public diary feed to read. Falls back to the "
            f"{USERNAME_ENV} environment variable when omitted, so it never needs "
            "to appear in a shell history; one of the two must be set."
        ),
    )
    parser.add_argument(
        "--count",
        type=feed_read.positive_int,
        default=1,
        help="How many most-recently-watched films to record.",
    )
    parser.add_argument(
        "--output",
        default=_DEFAULT_OUTPUT,
        help="Where to write the film record(s), relative to the working directory.",
    )
    parser.add_argument(
        "--no-director",
        action="store_true",
        # None, not False, when omitted: the formatter hides a None default, and a
        # flag's help already says what giving it does. Read for truth only.
        default=None,
        help="Skip the Wikidata director lookup and record a null director.",
    )
    parser.add_argument(
        "--feed-file",
        type=Path,
        default=None,
        help=(
            "Read the diary feed from this local file instead of fetching it, "
            "which makes a refresh reproducible with no network call."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Shared media-feeds TOML config file. Falls back to "
            "~/.config/media_feeds/config.toml when present; CLI options and "
            "environment variables take precedence."
        ),
    )
    return parser


def _poster_lookup(
    offline: bool,
    poster_fetch: feed_read.HeaderFetcher,
    config_token: str | None = None,
) -> PosterLookup:
    """The poster lookup this run uses: TMDB with the token, or none at all.

    None on an offline (`--feed-file`) run, which must make no network call, and
    none when `TMDB_TOKEN_ENV` and the config token are both unset or empty, said
    once on stderr, by the variable's name, never a value.
    """
    if offline:
        return _no_poster
    token = (os.environ.get(TMDB_TOKEN_ENV) or "").strip() or config_token
    if not token:
        print(
            f"film_scan: {TMDB_TOKEN_ENV} is unset, so no film gets a poster",
            file=sys.stderr,
        )
        return _no_poster
    return tmdb_poster_lookup(token, poster_fetch)


def _report_missing_posters(records: Sequence[FilmRecord]) -> None:
    """One stderr line counting the films left without a poster, when there are any.

    A count only, never a title: the reason is the lookup's (no token, no TMDB id,
    no TMDB poster, a failed request), and none of those is worth echoing a third
    party's text to a terminal for. A film with no poster is a text-only card, not
    an error, so the exit code does not change.
    """
    missing = sum(1 for record in records if record["poster"] is None)
    if missing:
        print(
            f"film_scan: {missing} of {len(records)} film(s) left without a poster",
            file=sys.stderr,
        )


def main(
    argv: list[str] | None = None,
    *,
    fetch: feed_read.Fetcher = feed_read.real_fetch,
    lookup: DirectorLookup = directors_for,
    poster_fetch: feed_read.HeaderFetcher = feed_read.real_fetch_with_headers,
) -> int:
    """Fetch, parse, and write up to `--count` film records. Returns the exit code.

    Runs `validate -> act -> confirm -> record`: parse args; resolve the feed body;
    pick the newest `--count` films; write the records; print a one-line
    confirmation. `fetch`, `lookup`, and `poster_fetch` are the three network
    injection seams every unit test replaces, so no unit test reaches the network.
    Unlike `newest_films`, `lookup`'s default here does resolve over the network: a
    bare command-line run is the case that should name the director, while the
    library default stays inert.
    """
    # First statement, before anything is printed: this tool's output is captured by
    # a pipe (a scheduled run, another tool's caller) as often as it is read in a
    # terminal, and a locale-derived encoding would fail on any non-ASCII film title.
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser()
    args = parser.parse_args(argv, namespace=argparse.Namespace(output=None))
    try:
        cfg = feed_read.load_config(args.config, explicit=args.config is not None)
    except feed_read.ConfigError as exc:
        print(f"film_scan: {exc}", file=sys.stderr)
        return _EXIT_BAD_INPUT

    # Validate the identity before the feed branch: CLI > env > config.
    if args.username is not None:
        username = args.username.strip()
        if not username:
            parser.error("--username must not be empty")
    else:
        username = (os.environ.get(USERNAME_ENV) or "").strip() or cfg.film_username
    if not username:
        parser.error(
            f"--username is required: pass it, or set {USERNAME_ENV} in the environment"
        )
    output_path = feed_read.resolve_output_path(
        args.output, _DEFAULT_OUTPUT, cfg.output_dir
    )

    try:
        # Statement form so coverage.py tracks both branch arcs explicitly.
        if args.feed_file is not None:
            body = feed_read.read_bounded_file(args.feed_file)
        else:
            body = fetch(feed_url(username), feed_read.FEED_TIMEOUT_SECONDS)
        items = feed_read.feed_items(body)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        # Never echoes the username: urllib's own exceptions (URLError, HTTPError,
        # socket.timeout) report a reason or an HTTP status, never the request URL,
        # and feed_read.feed_items' ValueError messages describe the XML, not the
        # request that fetched it, so `exc` here never carries the username.
        # Diagnostics go to stderr: stdout is the success summary, and a pipeline
        # reading it must not take a failure line for output.
        print(f"film_scan: could not read the diary feed: {exc}", file=sys.stderr)
        # An HTTPError is the refused response, body and all: close it here, the
        # same way the TMDB lookup closes its own, rather than leak the connection.
        if isinstance(exc, urllib.error.HTTPError):
            exc.close()
        # A 404 or 410 is final: its own exit, so a scheduled refresh does not retry.
        return feed_read.EXIT_FEED_GONE if feed_read.feed_gone(exc) else _EXIT_BAD_INPUT

    # Statement form so coverage.py tracks both branch arcs explicitly. Substituting
    # the no-op lookup rather than branching at the call site keeps `newest_films`
    # with exactly one way to be called.
    # Annotated, not inferred: without this mypy narrows `resolve` to the exact
    # signature of _no_director and then rejects the `lookup` arm as incompatible.
    resolve: DirectorLookup
    if args.no_director:
        resolve = _no_director
    else:
        resolve = lookup

    records = newest_films(
        items,
        args.count,
        lookup=resolve,
        poster_lookup=_poster_lookup(
            args.feed_file is not None, poster_fetch, cfg.film_tmdb_token
        ),
    )
    if not records:
        print("film_scan: no film found in the diary feed", file=sys.stderr)
        return _EXIT_NO_FILM
    try:
        feed_read.write_records(output_path, records)
    except OSError as exc:
        # Exit 2, not a traceback: an unusable --output is bad input, and the
        # previous record is still in place (the rename never happened).
        print(f"film_scan: could not write the record file: {exc}", file=sys.stderr)
        return _EXIT_BAD_INPUT
    _report_missing_posters(records)
    print(
        f"film_scan: wrote {len(records)} film(s), newest {feed_read.terminal_safe_text(str(records[0]['title']))} "
        f"({records[0]['watched']})"
    )
    return _EXIT_OK


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
