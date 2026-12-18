# Contributing to Quasarr

Run these commands from the repository root. For a searchable code map, install Trail with `npm install -g @trailhq/trail-code`, then run `trail build` and `trail map`.

## Quick development without Docker

Use Python 3.12+ and the uv version pinned in `pyproject.toml`. Copy `.env.example` to `.env` and set `INTERNAL_ADDRESS`.

```sh
uv sync --group dev
uv run Quasarr.py
```

This works for UI, API and provider development. Sites that require browser checks need the Docker runtime.

## Development with the browser runtime

```sh
docker compose -f docker/dev-services-compose.yml --profile combined up
```

This starts JDownloader and mounts your checkout into the Quasarr beta image. Restart Quasarr after Python edits. Set `CONFIG_VOLUMES` to choose a data directory or `QUASARR_DEV_IMAGE` to use a local combined image. Omit `--profile combined` to run JDownloader alone.

## Before opening a PR

Run `uv run python -X utf8 pre-commit.py` and review its changes. Use synthetic data and `.invalid` domains in tests. Keep real site addresses, credentials and captures out of Git.
