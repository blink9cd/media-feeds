"""Shared TOML configuration for the media-feeds tools.

Reads and writes `~/.config/media_feeds/config.toml` (or an explicit `--config` path)
so operators can configure identities, paths, and tokens once rather than exporting
environment variables or running from a specific working directory. CLI options and
environment variables still take precedence over values stored here.

Config files written by this module receive POSIX mode `0600` (readable and writable
by the current user alone) before the atomic rename, because they may hold API tokens.
"""

from __future__ import annotations

import json
import os
import shlex
import stat
import sys
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

#: Relative location beneath the user's home directory for the shared config file.
DEFAULT_CONFIG_REL = Path(".config") / "media_feeds" / "config.toml"

#: POSIX mode for config files and their parent directory: current user only.
_CONFIG_MODE = 0o600
_CONFIG_DIR_MODE = 0o700
_SHARED_BITS = stat.S_IRWXG | stat.S_IRWXO


class ConfigError(ValueError):
    """A media-feeds config file could not be read or parsed."""


@dataclass(frozen=True)
class MediaFeedsConfig:
    """Typed view of the shared media-feeds TOML config."""

    output_dir: str | None = None
    film_username: str | None = None
    film_tmdb_token: str | None = None
    book_user_id: str | None = None
    book_csv_dir: str | None = None
    book_source: str | None = None
    book_key: str | None = None
    album_library: str | None = None
    album_toolbox: str | None = None


def default_config_path() -> Path:
    """Default location of the shared media-feeds config file."""
    return Path.home() / DEFAULT_CONFIG_REL


def _section(data: Mapping[str, object], name: str) -> Mapping[str, object]:
    """Return a TOML table section or an empty mapping if omitted."""
    raw = data.get(name)
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ConfigError(f"[{name}] must be a TOML table")
    return raw


def _opt_str(section: Mapping[str, object], section_name: str, key: str) -> str | None:
    """Read an optional non-empty string field from a TOML section."""
    raw = section.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ConfigError(f"{section_name}.{key} must be a string")
    stripped = raw.strip()
    return stripped or None


def load_config(
    path: Path | None = None, *, explicit: bool = False
) -> MediaFeedsConfig:
    """Load `path` (or the default config path), returning empty config if absent.

    When `explicit` is True (the caller passed `--config`), a missing file raises
    `ConfigError`. An unreadable or malformed file always raises `ConfigError`.
    """
    target = path.expanduser() if path is not None else default_config_path()
    if not target.exists() and not target.is_symlink():
        if explicit:
            raise ConfigError(f"config file not found: {target.name}")
        return MediaFeedsConfig()
    if target.is_symlink() and not target.exists():
        raise ConfigError(f"config file is a broken symlink: {target.name}")
    try:
        raw_text = target.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"could not read config {target.name}: {exc}") from exc
    try:
        parsed = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {target.name}: {exc}") from exc

    paths = _section(parsed, "paths")
    film = _section(parsed, "film_scan")
    book = _section(parsed, "book_scan")
    album = _section(parsed, "album_scan")
    return MediaFeedsConfig(
        output_dir=_opt_str(paths, "paths", "output_dir"),
        film_username=_opt_str(film, "film_scan", "username"),
        film_tmdb_token=_opt_str(film, "film_scan", "tmdb_token"),
        book_user_id=_opt_str(book, "book_scan", "user_id"),
        book_csv_dir=_opt_str(book, "book_scan", "csv_dir"),
        book_source=_opt_str(book, "book_scan", "source"),
        book_key=_opt_str(book, "book_scan", "key"),
        album_library=_opt_str(album, "album_scan", "library"),
        album_toolbox=_opt_str(album, "album_scan", "toolbox"),
    )


def config_has_secret(cfg: MediaFeedsConfig) -> bool:
    """Whether `cfg` stores any API token or key."""
    return bool(cfg.film_tmdb_token or cfg.book_key)


def check_config_permissions(path: Path) -> str | None:
    """Return a warning message if `path` is group- or world-accessible on POSIX."""
    if sys.platform == "win32":
        return None  # pragma: only-on win32 - no POSIX mode bits
    mode = stat.S_IMODE(path.stat().st_mode)  # pragma: only-on posix
    if mode & _SHARED_BITS:  # pragma: only-on posix
        return (
            f"config file has permissive mode {oct(mode)}; "
            f"fix with: chmod 600 {shlex.quote(str(path))}"
        )
    return None  # pragma: only-on posix


def _toml_str(value: str) -> str:
    """Encode a Python string as a TOML basic string literal."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ConfigError("config value contains an unpaired surrogate") from exc
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _render_section(name: str, entries: list[tuple[str, str | None]]) -> list[str]:
    """Render one TOML section when at least one entry is populated."""
    populated = [(k, v) for k, v in entries if v is not None]
    if not populated:
        return []
    lines = [f"[{name}]"]
    lines.extend(f"{k} = {_toml_str(v)}" for k, v in populated)
    return lines


def render_config_toml(cfg: MediaFeedsConfig, *, redact_secrets: bool = False) -> str:
    """Serialize `cfg` as a TOML document, optionally redacting token values."""
    tmdb_val = (
        "<redacted>"
        if redact_secrets and cfg.film_tmdb_token is not None
        else cfg.film_tmdb_token
    )
    key_val = (
        "<redacted>" if redact_secrets and cfg.book_key is not None else cfg.book_key
    )
    sections = [
        _render_section("paths", [("output_dir", cfg.output_dir)]),
        _render_section(
            "film_scan",
            [("username", cfg.film_username), ("tmdb_token", tmdb_val)],
        ),
        _render_section(
            "book_scan",
            [
                ("user_id", cfg.book_user_id),
                ("csv_dir", cfg.book_csv_dir),
                ("source", cfg.book_source),
                ("key", key_val),
            ],
        ),
        _render_section(
            "album_scan",
            [("library", cfg.album_library), ("toolbox", cfg.album_toolbox)],
        ),
    ]
    blocks = ["\n".join(sec) for sec in sections if sec]
    if not blocks:
        return "# media-feeds configuration\n"
    return "\n\n".join(blocks) + "\n"


def _give_config_mode(descriptor: int) -> None:
    """Set mode `0600` on the open temp file on POSIX hosts."""
    if sys.platform == "win32":
        return  # pragma: only-on win32 - no POSIX mode bits, no fchmod before 3.13
    os.fchmod(descriptor, _CONFIG_MODE)  # pragma: only-on posix


def _is_default_config_dir(parent: Path) -> bool:
    """Whether `parent` lexically names the dedicated default config directory."""
    # Reject parent-traversal segments before abspath: collapsing `symlink/..` lexically
    # would match the default dir while the OS opens the symlink target's parent instead.
    if ".." in parent.parts:
        return False
    # Lexical abspath (never resolve()): a symlink at ~/.config/media_feeds pointing to
    # a shared directory must not make that shared directory look like the default dir.
    return os.path.abspath(parent) == os.path.abspath(default_config_path().parent)


def _give_dir_mode(path: Path) -> None:
    """Set mode `0700` on a real config directory without following symlinks on POSIX."""
    if sys.platform == "win32":
        return  # pragma: only-on win32 - no POSIX mode bits
    # O_NOFOLLOW + O_DIRECTORY + fchmod avoids a symlink-swap TOCTOU on the target dir.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW  # pragma: only-on posix
    dir_fd = os.open(path, flags)  # pragma: only-on posix
    try:  # pragma: only-on posix
        os.fchmod(dir_fd, _CONFIG_DIR_MODE)  # pragma: only-on posix
    finally:  # pragma: only-on posix
        os.close(dir_fd)  # pragma: only-on posix


def _has_symlink_component_under_home(parent: Path) -> bool:
    """Whether `parent` or any ancestor strictly below `Path.home()` is a symlink."""
    home_abs = Path(os.path.abspath(Path.home()))
    current = Path(os.path.abspath(parent))
    while current != home_abs and current.parent != current:
        if current.is_symlink():
            return True
        current = current.parent
    return False


def _ensure_parent_dir(parent: Path) -> None:
    """Create `parent`, setting POSIX `0700` only if newly created or the default dir."""
    if parent.parent != parent:
        parent.parent.mkdir(parents=True, exist_ok=True)
    try:
        parent.mkdir(mode=_CONFIG_DIR_MODE, exist_ok=False)
    except FileExistsError:
        if _is_default_config_dir(parent) and not _has_symlink_component_under_home(
            parent
        ):
            _give_dir_mode(parent)
    else:
        _give_dir_mode(parent)


def write_config(path: Path, cfg: MediaFeedsConfig) -> None:
    """Write `cfg` to `path` atomically with mode `0600` on POSIX.

    Only newly created parent directories or the dedicated default config directory
    receive mode `0700`; existing shared parent directories are never chmodded.
    """
    target = path.expanduser()
    text = render_config_toml(cfg)
    _ensure_parent_dir(target.parent)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent, prefix=target.name + ".", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            _give_config_mode(handle.fileno())
            handle.write(text)
        os.replace(tmp, target)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise


def resolve_output_path(
    cli_output: str | None, default_rel: str, output_dir: str | None
) -> Path:
    """Resolve an adapter's output path: CLI `--output` > `config.output_dir` > default."""
    if cli_output is not None:
        return Path(cli_output).expanduser()
    if output_dir is not None:
        return Path(output_dir).expanduser() / Path(default_rel).name
    return Path(default_rel)
