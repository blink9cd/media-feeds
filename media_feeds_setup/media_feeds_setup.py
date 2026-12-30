#!/usr/bin/env python3
"""Initialize and diagnose the shared media-feeds configuration and prerequisites.

Provides two modes:

- `--mode init`: prompts interactively for Letterboxd username, TMDB API read token,
  Goodreads user id and CSV export directory, music library and Apple Music toolbox
  paths, and shared output directory, then writes `~/.config/media_feeds/config.toml`
  (or `--config`) atomically with POSIX mode `0600`. Dry-runs by default unless
  `--apply` is passed or the operator confirms interactively.
- `--mode doctor`: checks config presence and permissions, environment variables,
  Goodreads CSV directory, `mutagen`, and `apple-music-toolbox` availability, and
  prints actionable fix commands for any missing item.
"""

from __future__ import annotations

import argparse
import getpass
import importlib.util
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

# Put the vendored libraries, sibling tool folders, and album_scan/src on sys.path from
# this repository's root, one fixed candidate per name and never a search up the ancestors
# (stdio_utf8/stdio_utf8.md, "How this project's tools import it", says why).
sys.path += [
    str(Path(__file__).resolve().parents[1] / name)
    for name in ("stdio_utf8", "help_formatter", "feed_read", "cover_art")
] + [str(Path(__file__).resolve().parents[1] / "album_scan" / "src")]

import apple_source  # noqa: E402 - follows the sys.path bootstrap above
import feed_read  # noqa: E402 - follows the sys.path bootstrap above
import help_formatter  # noqa: E402 - follows the sys.path bootstrap above
import stdio_utf8  # noqa: E402 - follows the sys.path bootstrap above

PromptFn = Callable[[str], str]
ConfirmFn = Callable[[str], bool]

_EXIT_OK = 0
_EXIT_MISSING = 1
_EXIT_BAD_INPUT = 2

_MODES = ("init", "doctor")
_VALID_BOOK_SOURCES = ("widget", "rss", "csv", "both")

_FILM_USER_ENV = "FILM_SCAN_USERNAME"
_TMDB_TOKEN_ENV = "FILM_SCAN_TMDB_TOKEN"
_BOOK_USER_ENV = "BOOK_SCAN_USER_ID"
_BOOK_CSV_ENV = "BOOK_SCAN_CSV_DIR"
_BOOK_SOURCE_ENV = "BOOK_SCAN_SOURCE"
_TOOLBOX_ENV = "APPLE_MUSIC_TOOLBOX"


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser with named options only."""
    parser = argparse.ArgumentParser(
        description=(
            "Initialize ~/.config/media_feeds/config.toml or check prerequisites "
            "for film_scan, book_scan, and album_scan."
        ),
        formatter_class=help_formatter.UnsetHidingFormatter,
        epilog=(
            "Prerequisites: Python 3.12+ (and `pip install .` for album_scan's mutagen).\n\n"
            "Run order: run `--mode init` once to create the shared config file, then "
            "`--mode doctor` to verify all tools and paths before running the adapters.\n\n"
            "Exit codes: 0 ready (or init complete / dry-run) - 1 doctor found one or "
            "more missing required items - 2 invalid arguments or unreadable config."
        ),
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=_MODES,
        help="init: scaffold shared config.toml; doctor: verify config, env, and tools.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Config file path to read or write. Defaults to "
            "~/.config/media_feeds/config.toml."
        ),
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        default=None,
        help="For --mode init, write the config file without prompting for confirmation.",
    )
    return parser


def _default_confirm(question: str) -> bool:
    """Ask a yes/no confirmation question when stdin is an interactive terminal."""
    if not sys.stdin.isatty():
        return False
    reply = input(question).strip().lower()
    return reply in ("y", "yes")


def _ask(prompt_fn: PromptFn, label: str, current: str | None) -> str | None:
    """Prompt for one plain-text setting, keeping `current` when input is blank."""
    suffix = f" [{current}]" if current else ""
    raw = prompt_fn(f"{label}{suffix}: ").strip()
    return raw if raw else current


def _ask_secret(prompt_fn: PromptFn, label: str, current: str | None) -> str | None:
    """Prompt for one secret setting without echoing its value."""
    suffix = " [<set>]" if current else ""
    raw = prompt_fn(f"{label}{suffix}: ").strip()
    return raw if raw else current


def _is_valid_toolbox(candidate: Path) -> bool:
    """Whether `candidate` contains both required apple-music-toolbox modules."""
    return candidate.is_dir() and apple_source.is_toolbox(candidate)


def _find_sibling_toolbox(
    start: Path | None = None,
    *,
    stop_at: Path | None = None,
    user_id: Callable[[], int | None] = apple_source.current_uid,
) -> Path | None:
    """Search ancestors up to `stop_at` (or home) for a trusted sibling toolbox."""
    uid = user_id()
    origin = start or Path(__file__)
    boundary = stop_at or Path.home()
    for ancestor in apple_source.search_folders(origin, boundary):
        for name in apple_source.TOOLBOX_FOLDER_NAMES:
            candidate = ancestor / name
            if (
                _is_valid_toolbox(candidate)
                and apple_source.untrusted_reason(candidate, uid) is None
            ):
                return candidate
    return None


def _write_or_error(target: Path, cfg: feed_read.MediaFeedsConfig) -> int:
    """Write `cfg` atomically or exit 2 with a stderr message on failure."""
    try:
        feed_read.write_config(target, cfg)
    except (OSError, feed_read.ConfigError) as exc:
        print(f"media_feeds_setup: could not write {target}: {exc}", file=sys.stderr)
        return _EXIT_BAD_INPUT
    print(f"media_feeds_setup: wrote {target}")
    return _EXIT_OK


def _run_init(
    target: Path,
    *,
    apply: bool,
    prompt: PromptFn,
    secret_prompt: PromptFn,
    confirm: ConfirmFn,
) -> int:
    """Prompt for shared settings and write `target` atomically (mode 0600)."""
    try:
        existing = feed_read.load_config(target, explicit=False)
    except feed_read.ConfigError as exc:
        print(f"media_feeds_setup: {exc}", file=sys.stderr)
        return _EXIT_BAD_INPUT

    cfg = feed_read.MediaFeedsConfig(
        film_username=_ask(prompt, "Letterboxd username", existing.film_username),
        film_tmdb_token=_ask_secret(
            secret_prompt, "TMDB API read token (optional)", existing.film_tmdb_token
        ),
        book_user_id=_ask(prompt, "Goodreads user id", existing.book_user_id),
        book_csv_dir=_ask(
            prompt, "Goodreads CSV export directory (optional)", existing.book_csv_dir
        ),
        album_library=_ask(
            prompt, "Music library directory (optional)", existing.album_library
        ),
        album_toolbox=_ask(
            prompt, "apple-music-toolbox directory (optional)", existing.album_toolbox
        ),
        output_dir=_ask(
            prompt, "Shared JSON output directory (optional)", existing.output_dir
        ),
        book_source=existing.book_source,
        book_key=existing.book_key,
    )
    try:
        preview = feed_read.render_config_toml(cfg, redact_secrets=True)
    except feed_read.ConfigError as exc:
        print(f"media_feeds_setup: {exc}", file=sys.stderr)
        return _EXIT_BAD_INPUT
    if apply:
        return _write_or_error(target, cfg)

    print(f"Planned config for {target}:\n")
    print(preview, end="")
    if confirm(f"Write config to {target}? [y/N]: "):
        return _write_or_error(target, cfg)
    print(f"media_feeds_setup: dry run; pass --apply or confirm to write {target}")
    return _EXIT_OK


def _check_csv_dir(
    csv_dir_str: str | None, *, required: bool = False
) -> tuple[bool, str]:
    """Check Goodreads CSV export directory readiness."""
    if not csv_dir_str:
        if required:
            return (
                True,
                f"[MISSING] Goodreads CSV dir unset (required for --source csv or both; "
                f"set {_BOOK_CSV_ENV} or book_scan.csv_dir)",
            )
        return (
            False,
            f"[WARN] Goodreads CSV dir unset (optional unless using --source csv or both; "
            f"set {_BOOK_CSV_ENV} or book_scan.csv_dir)",
        )
    csv_dir = Path(csv_dir_str).expanduser()
    if not csv_dir.is_dir():
        return (
            True,
            f"[MISSING] Goodreads CSV dir does not exist: {csv_dir} "
            "(create it or update book_scan.csv_dir)",
        )
    if not any(csv_dir.glob("*.csv")):
        return (
            False,
            f"[WARN] Goodreads CSV dir exists but holds no .csv files: {csv_dir}",
        )
    return (False, f"[OK] Goodreads CSV dir ready: {csv_dir}")


def _check_toolbox(
    cfg_toolbox: str | None,
    *,
    user_id: Callable[[], int | None] = apple_source.current_uid,
) -> str:
    """Check apple-music-toolbox availability and trust for album_scan's Music.app source."""
    configured = (os.environ.get(_TOOLBOX_ENV) or "").strip() or cfg_toolbox
    if configured:
        candidate = Path(configured).expanduser()
        if not _is_valid_toolbox(candidate):
            return (
                f"[WARN] apple-music-toolbox path invalid: {candidate} "
                f"(fix {_TOOLBOX_ENV} or album_scan.toolbox for --source music)"
            )
        reason = apple_source.untrusted_reason(candidate, user_id())
        if reason is not None:
            return (
                f"[WARN] apple-music-toolbox path untrusted ({reason}): {candidate} "
                f"(fix {_TOOLBOX_ENV} or album_scan.toolbox for --source music)"
            )
        return f"[OK] apple-music-toolbox ready: {candidate}"
    sibling = _find_sibling_toolbox(user_id=user_id)
    if sibling is not None:
        return f"[OK] apple-music-toolbox found beside checkout: {sibling}"
    return (
        "[WARN] apple-music-toolbox not found (optional; needed only for "
        f"album_scan --source music/auto; clone beside checkout, set {_TOOLBOX_ENV}, "
        "or set album_scan.toolbox)"
    )


def _run_doctor(target: Path) -> int:
    """Check config, permissions, env vars, CSV dir, mutagen, and toolbox."""
    lines: list[str] = []
    missing = False

    if target.is_symlink() and not target.exists():
        print(
            f"media_feeds_setup: config file is a broken symlink: {target}",
            file=sys.stderr,
        )
        return _EXIT_BAD_INPUT
    if target.exists():
        try:
            cfg = feed_read.load_config(target, explicit=True)
        except feed_read.ConfigError as exc:
            print(f"media_feeds_setup: {exc}", file=sys.stderr)
            return _EXIT_BAD_INPUT
        perm_warn = feed_read.check_config_permissions(target)
        if perm_warn is not None:
            lines.append(f"[WARN] {perm_warn}")
        else:
            lines.append(f"[OK] config file readable with safe permissions: {target}")
    else:
        cfg = feed_read.MediaFeedsConfig()
        lines.append(
            f"[WARN] config file not found: {target} "
            "(run media_feeds_setup.py --mode init to create it)"
        )

    film_user = (os.environ.get(_FILM_USER_ENV) or "").strip() or cfg.film_username
    if film_user:
        lines.append("[OK] film_scan Letterboxd username configured")
    else:
        missing = True
        lines.append(
            f"[MISSING] film_scan username unset: set {_FILM_USER_ENV} "
            "or run media_feeds_setup.py --mode init"
        )

    tmdb_token = (os.environ.get(_TMDB_TOKEN_ENV) or "").strip() or cfg.film_tmdb_token
    if tmdb_token:
        lines.append("[OK] film_scan TMDB token configured")
    else:
        lines.append(
            f"[WARN] {_TMDB_TOKEN_ENV} unset: film_scan will omit posters "
            "(set env var or film_scan.tmdb_token)"
        )

    raw_env_source = os.environ.get(_BOOK_SOURCE_ENV)
    env_source = raw_env_source if raw_env_source and raw_env_source.strip() else None
    raw_source = env_source or cfg.book_source or "widget"
    valid_source = raw_source in _VALID_BOOK_SOURCES
    if not valid_source:
        missing = True
        lines.append(
            f"[MISSING] book_scan source is invalid: {raw_source!r} "
            f"(expected one of {', '.join(_VALID_BOOK_SOURCES)})"
        )
    need_book_user = valid_source and raw_source in ("widget", "rss", "both")
    need_csv_dir = valid_source and raw_source in ("csv", "both")

    book_user = (os.environ.get(_BOOK_USER_ENV) or "").strip() or cfg.book_user_id
    if book_user:
        lines.append("[OK] book_scan Goodreads user id configured")
    elif need_book_user:
        missing = True
        lines.append(
            f"[MISSING] book_scan user id unset: set {_BOOK_USER_ENV} "
            "or run media_feeds_setup.py --mode init"
        )
    elif valid_source:
        lines.append(f"[OK] book_scan user id not required for source {raw_source!r}")

    csv_missing, csv_line = _check_csv_dir(
        (os.environ.get(_BOOK_CSV_ENV) or "").strip() or cfg.book_csv_dir,
        required=need_csv_dir,
    )
    missing = missing or csv_missing
    lines.append(csv_line)

    if importlib.util.find_spec("mutagen") is not None:
        lines.append("[OK] album_scan dependency mutagen is installed")
    else:
        missing = True
        lines.append(
            "[MISSING] mutagen is not installed: run `pip install .` in this project"
        )

    lines.append(_check_toolbox(cfg.album_toolbox))

    if cfg.output_dir:
        out_dir = Path(cfg.output_dir).expanduser()
        if out_dir.is_dir() or out_dir.parent.is_dir():
            lines.append(f"[OK] shared output_dir configured: {out_dir}")
        else:
            lines.append(
                f"[WARN] shared output_dir parent does not exist yet: {out_dir}"
            )

    for line in lines:
        print(line)
    return _EXIT_MISSING if missing else _EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    prompt: PromptFn = input,
    secret_prompt: PromptFn = getpass.getpass,
    confirm: ConfirmFn = _default_confirm,
) -> int:
    """Entry point for `--mode init` and `--mode doctor`."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.mode == "doctor" and args.apply:
        parser.error("--apply is valid only with --mode init")
    target = (
        args.config.expanduser()
        if args.config is not None
        else feed_read.default_config_path()
    )
    if args.mode == "init":
        return _run_init(
            target,
            apply=bool(args.apply),
            prompt=prompt,
            secret_prompt=secret_prompt,
            confirm=confirm,
        )
    return _run_doctor(target)


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
