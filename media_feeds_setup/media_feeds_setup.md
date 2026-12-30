# media_feeds_setup

Interactive initializer and prerequisite doctor for `film_scan`, `book_scan`, and `album_scan`.

Instead of exporting multiple environment variables on every run and changing into a consumer
site's working directory, operators can store defaults once in
`~/.config/media_feeds/config.toml` (mode `0600`) and verify every tool's readiness before
refreshing records. Explicit CLI options and environment variables still override the config
file, so existing scripted invocations remain unchanged.

## Usage

```bash
python media_feeds_setup/media_feeds_setup.py --mode init
python media_feeds_setup/media_feeds_setup.py --mode init --apply
python media_feeds_setup/media_feeds_setup.py --mode doctor
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--mode {init,doctor}` | required | `init` prompts for settings and writes `config.toml`; `doctor` checks config, permissions, environment variables, CSV exports, `mutagen`, and `apple-music-toolbox` (including the same toolbox trust checks as `album_scan`). |
| `--config PATH` | `~/.config/media_feeds/config.toml` | Config file path to read or write. |
| `--apply` | off | With `--mode init`, write the config file immediately without interactive confirmation. |

## Config file format

```toml
[paths]
output_dir = "~/site/src/data"

[film_scan]
username = "sample-letterboxd-user"
tmdb_token = "<your-tmdb-read-token>"

[book_scan]
user_id = "12345678"
csv_dir = "~/Downloads/goodreads"
source = "widget"
key = "<optional-goodreads-rss-key>"

[album_scan]
library = "~/Music/Albums"
toolbox = "~/src/apple-music-toolbox"
```

Config files written by `--mode init` receive POSIX mode `0600` (readable and writable by the
current user alone) before the atomic rename.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | `init` completed (or dry-run previewed), or `doctor` found all required items ready. |
| `1` | `doctor` found one or more missing required items and printed actionable fix steps. |
| `2` | Invalid arguments or an unreadable / malformed config file. |
