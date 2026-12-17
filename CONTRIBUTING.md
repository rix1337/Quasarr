# Development Setup for Pull Requests

To test your changes before submitting a pull request:

**1. Prepare your Environment with `uv`**

Ensure you have the development tools (like `ruff`) installed and your environment synced:

Use the uv version specified by `required-version` in `pyproject.toml`. CI uses the same version to keep lockfile output consistent.

```bash
uv sync --group dev
```

Install the pre-commit hook that ensures linting, formatting and version upgrades through pre-commit.py

```bash
uv run pre-commit install
```

**2. Run Quasarr**

```bash
uv run Quasarr.py
```

**3. Start the required services using the `dev-services-compose.yml` file**

```bash
CONFIG_VOLUMES=/path/to/config docker-compose -f docker/dev-services-compose.yml up
```

Replace `/path/to/config` with your desired configuration location.
The `CONFIG_VOLUMES` environment variable is **mandatory**.

The default profile starts JDownloader and Watchtower. Run the combined profile
to test Quasarr with the embedded workers. From the Quasarr root, with the
SponsorsHelper checkout next to it:

```bash
docker build --target runtime -t quasarr-runtime:local ../SponsorsHelper
uv build --wheel --out-dir docker/dist
CONFIG_VOLUMES=/path/to/config docker compose -f docker/dev-services-compose.yml --profile combined up --build
```

Keep one wheel in `docker/dist` before building the image. The combined profile
mounts the local `quasarr/` package read-only. Restart the Quasarr service to load
source edits. Rebuild the runtime image after editing SponsorsHelper.

**4. Validate your changes**

Use the `cli_tester.py` script to simulate Radarr, Sonarr, and Magazarr interactions.

```bash
uv run cli_tester.py
```

This tool allows you to test searches, feeds, and downloads without needing the full stack of services running.

After changing the site wizard or its suggestions, check that it still sets up every configured built-in site that
needs no code on its own. It drives the wizard in WebKit (run `uv run --with playwright playwright install webkit`
once) and needs `USER`, `PASS` and `QUASARR_API_KEY` in `.env`:

```bash
uv run --with playwright python wizard_tester.py
```

---

### Code Quality & Maintenance

The CI pipeline enforces strict code styling and import optimization. Please run this commands before pushing your
changes. Alternatively, set up the pre-commit hook as described above.

**Format code, upgrade dependencies, run tests and bump the version:**

```bash
uv run pre-commit.py
```

Dependencies are upgraded automatically on every run.

The same command checks Trail knowledge for private content before staging files.
Documentation and learning rules live in `.trail/learnings/23-documentation-policy.md`.

Before agent work, install Trail with `npm install -g @trailhq/trail-code`. Run `trail build`
once when the local map is missing, then use `trail map`, `trail ask`, `trail grep`,
`trail skeleton`, or `trail callers`. Generated `.trail/cache/` files stay gitignored;
only curated decisions are shared. Agents must stop and ask for installation
if Trail is missing.

Commit learnings with the changes they explain; teammates receive them through
Git and generate their own map from their checkout. No shared map or Trail cloud
account is required.

Run `uv run python check_trail.py` for the standalone content check, and
`trail check` before committing.

After CI pushes auto-fixes, it dispatches a read-only follow-up to validate and build that commit without repeating the dependency upgrade.
