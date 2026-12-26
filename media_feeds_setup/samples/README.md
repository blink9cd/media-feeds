# media_feeds_setup samples

Sample shared configuration file for hand-verifying `--mode doctor` without touching
`~/.config/media_feeds/config.toml`:

```bash
python media_feeds_setup/media_feeds_setup.py --mode doctor \
  --config media_feeds_setup/samples/sample_config.toml
```

`sample_config.toml` uses placeholder values only (no real usernames or credentials).
