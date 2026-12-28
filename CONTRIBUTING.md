# Contributing to Quasarr

> [!IMPORTANT]
> **Ask before you write code.** Quasarr's feature set is deliberately limited, and we don't merge small or low-effort PRs.
>
> Before you start, you must ask in the [SimpleX group](https://smp14.simplex.im/c#huQ65mF5BdP6HJ7wCfByVkwy6w2zghW3WF-YLK8O5wc) whether your PR is wanted, so you don't waste your time on something we won't merge.
>
> You can skip this step only for:
>
> - support for a new site
> - a fix for an important bug
>
> For most bugs, [open an issue](https://github.com/rix1337/Quasarr/issues/new/choose). Automated agents watch new issues and handle minor fixes.

Run these commands from the repository root. For a searchable code map, install Trail with `npm install -g @trailhq/trail-code`, then run `trail build` and `trail map`.

## Quick development without Docker

Use Python 3.12+ and the uv version pinned in `pyproject.toml`. Copy `.env.example` to `.env` and set `INTERNAL_ADDRESS`.

```sh
uv sync --group dev
uv run Quasarr.py
```

This works for UI, API and provider development. Restart it after Python edits. Sites that require browser checks and GitHub sign-in also need the browser runtime.

## Development with the browser runtime

With Docker running, start Quasarr like this instead:

```sh
uv run docker/dev_runtime.py
```

Your checkout still runs directly on your machine with the same `.env` and data. Only the browser runtime of the released image runs in Docker, connected as in production. There is nothing to build, and the runtime opens no ports. Stop both with Ctrl+C. On Windows, run it inside WSL.

To test CAPTCHA solving, sign in under Settings > CAPTCHA solving. The runtime checks your own sponsor or contributor access with GitHub.

Set `QUASARR_RUNTIME_IMAGE` to use another runtime image.

## Development with JDownloader

```sh
docker compose -f docker/dev-services-compose.yml up
```

Set `CONFIG_VOLUMES` to choose a data directory.

## Before opening a PR

Run `uv run python -X utf8 pre-commit.py` and review its changes. Use synthetic data and `.invalid` domains in tests. Keep real site addresses, credentials and captures out of Git.
