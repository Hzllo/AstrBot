# HaulBot Core development

This repository owns the Python core and `dashboard/` WebUI. The separate [HaulBot Desktop repository](https://github.com/Hzllo/HaulBot-desktop) owns native windows, the tray, managed runtime and installers. Each repository must remain independently cloneable and buildable.

## Branches and upstream updates

- `origin` is `Hzllo/AstrBot`; `upstream` is `AstrBotDevs/AstrBot`.
- `main` tracks upstream `master` and contains official source only. HaulBot product code lives on `master`.
- Start requirements from the latest `origin/master`, using `feat/` or `fix/`. Develop and fix only on that requirement branch. Merge approved, validated requirements into `master`.
- Upstream synchronization first advances `main` from a selected `upstream/master` commit. Create an upgrade requirement branch from product `master`, merge `main`, resolve conflicts while preserving HaulBot requirements, and verify before integration.
- A fork sync does not prove the combined product works. Review new branding, update/download sources, authentication, plugin contracts and Core/WebUI bundle identity. Do not overwrite product `master` with upstream source.
- Checkout, merge, commit, push and release publication require explicit user authorization. Confirm existing authorization before asking again. Keep unrelated local changes intact.
- Requirement-branch code is unreleased development code, not a compatibility baseline. Replace superseded implementations, tests and configuration; design migrations only with evidence of production data, external consumers or an explicit rollout window.

## Desktop build contract

Desktop normally fetches `https://github.com/Hzllo/AstrBot.git`, resolves product `master` once at build start and uses that exact commit for the entire build. It builds this repository's WebUI and packages this core with its runtime. The installer and matching source archives record both Core and Desktop commits. Core and Desktop synchronize with their own upstream repositories independently.

The WebUI build reads `VITE_HAULBOT_HIDDEN_PLATFORM_TYPES`, a comma-separated list of bot platform types hidden when creating a bot. When it is unset, `qq_official`, `qq_official_webhook`, `aiocqhttp`, `discord`, `misskey`, `slack`, `line`, `satori`, `kook` and `mattermost` are hidden; an empty value hides none. Existing bots of hidden types keep loading, editing and running. Desktop passes the variable in the environment of its WebUI build step, for example `VITE_HAULBOT_HIDDEN_PLATFORM_TYPES=discord,slack`.

An explicit `ASTRBOT_SOURCE_DIR` in Desktop is a deliberate local-source override, not a required sibling checkout. Desktop's own development guide defines its clean-source and source-identity checks. Editing files inside Desktop's ignored `vendor/` directory is not how product changes are maintained.

Keep the technical `astrbot` Python namespace, plugin declarations, API routes, configuration keys and Desktop Bridge contracts unless a requirement explicitly changes them. Product-facing labels use HaulBot; attribution and license references keep the original project names. Packaged data lives in `~/.haulbot` without automatic migration of official `~/.astrbot` data.

The [bundled official knowledge base](official-knowledge-base.md) defines its source location,
background import, managed-document update/deletion rules and Desktop manifest contract.

## Verification and review

Run unit tests for changed behavior, then affected regression checks. Review the final diff independently for the requirement and coding standards, fix failures on the requirement branch, then repeat affected checks. Do not describe untested model accounts, plugin installs, OS versions or installers as accepted.

For virtual-person initialization performance acceptance, run `uv run pytest tests/unit/test_virtual_person_service.py -q -s -k 'synthetic_initialization_performance_acceptance or thousand_analysis_batches_keep_scheduling_bounded'`. These public `start`/`use_collected` checks use temporary data and fixed-delay fake models, compare the serial baseline with the final input budgets, grouping and concurrency over dozens of batches, and exercise a thousand batches without simulated network waits; retain the printed wall time, maximum active calls and total model calls with the acceptance result. Also run the complete service test file to verify checkpoint reuse, bounded retries, progress, independent output failures and cancellation without real accounts or personal materials.

- Python: `uv run ruff format --check .`, `uv run ruff check .`, then focused `uv run pytest` cases for changed modules. Source paths/startup/distribution changes include `tests/test_haulbot_distribution.py`, `tests/test_main.py` and `tests/test_runtime_env.py`.
- Onboarding/authentication: include `tests/test_onboarding_eligibility.py` and relevant API/auth cases.
- API/schema changes: update `openspec/openapi-v1.yaml` and run `cd dashboard && pnpm generate:api`; update facade callers and affected contract tests. When API documentation changes, also run `cd dashboard && pnpm generate:docs:openapi` and inspect the generated docs.
- WebUI: from `dashboard/`, run `node --test tests/*.test.mjs`, `pnpm i18n:check`, `pnpm typecheck` and `pnpm build` when affected. The build includes the matching Core version marker.
- Development rules only: check the changed Markdown links, skill frontmatter and `git diff --check`. Runtime tests and installer builds are unnecessary unless behavior or build inputs also changed.
- Navigation, page structure or terminology: follow the bilingual instructions, screenshot and changelog checklist in [CONTRIBUTING.md](../CONTRIBUTING.md), then run `cd docs && pnpm docs:build`.

## Setup commands

### Core

```
uv sync --group dev
uv run main.py
```

Exposed an API server on `http://localhost:6185` by default.

To use the browser workbench from source, use Node.js 24 and run
`npm ci --prefix astrbot/builtin_stars/haulbot_browser --ignore-scripts --no-bin-links`.
Desktop prepares these dependencies automatically. The plugin looks for the Chromium revision
required by Playwright in its browser cache. It downloads Chromium only when the user selects
**Install Chromium**. Chat profiles remain separate under the plugin's data directory.
Run `node --test tests/test_haulbot_browser_*.mjs` to check the browser controls without launching Chromium.

### Dashboard(WebUI)

```
cd dashboard
pnpm install --frozen-lockfile
pnpm dev
```

Runs on `http://localhost:3000` by default.

## Pre-commit setup

AstrBot uses [pre-commit](https://pre-commit.com/) hooks to automatically format and lint Python code before each commit. The hooks run `ruff check`, `ruff format`, and `pyupgrade` (see [`.pre-commit-config.yaml`](../.pre-commit-config.yaml) for details).

To set it up:

```bash
pip install pre-commit
pre-commit install
```

After installation, the hooks will run automatically on `git commit`. You can also run them manually at any time:

```bash
ruff format .
ruff check .
```

> **Note:** If you use VSCode, install the `Ruff` extension for real-time formatting and linting in the editor.

## Coding standards

Read the [project development skill](../skills/project-development/SKILL.md), then only the reference
for the affected architecture, Python or Vue/TypeScript work. It owns implementation, logging,
resource-lifecycle and internationalization rules; this guide owns development commands and delivery.
The [contribution checklist](../CONTRIBUTING.md) owns WebUI instruction and screenshot updates.

## PR instructions

Use conventional commits for repository commits.

1. Title format: use conventional commit messages
2. Use English to write PR title and descriptions.

## Release versions

The dashboard lists only `changelogs/haulbot/v<version>.md`, starting with `v4.30.4.md`. Add one Markdown file per HaulBot release. The newest bundled note opens first, independently of the Core compatibility version. Review generated drafts for user-facing HaulBot changes before merging.

Use a short-lived `release/*` branch for each release. The release branch is the stabilization area for version bumps, changelog updates, release-blocking fixes, and final validation only. Do not add unrelated features or broad refactors to a release branch.

Prepare a release from a clean worktree with:

```bash
uv run python scripts/prepare_release.py 4.30.5
```

The script updates `pyproject.toml` and `astrbot/__init__.py`, creates `changelogs/haulbot/v4.30.5.md`, runs the required Python checks, and prints the remaining steps. Review the Markdown before merging. It supplies both the offline changelog and the matching [Desktop release](https://github.com/Hzllo/HaulBot-desktop/blob/master/docs/development.md#ci-与发行) notes. Sync the Desktop version to the same Core version before building. The Desktop workflow creates its own tag on the Desktop commit when publication is selected.

Use these flags when needed:

```bash
uv run python scripts/prepare_release.py 4.30.5 --generate-api-client
uv run python scripts/prepare_release.py 4.30.5 --dashboard-build
uv run python scripts/prepare_release.py 4.30.5 --commit --push
```

Open a PR from `release/4.30.5` to `master`. The PR title must use the conventional commit format, for example `chore: bump version to 4.30.5`. Only when release and tag publication are authorized, create and push the tag from the merged product commit:

```bash
git checkout master
git pull --ff-only origin master
git tag v4.30.5
git push origin v4.30.5
```

For one-off release candidate branches, delete the release branch after the tag is pushed and verified. For maintained release lines, use a branch such as `release/4.30` and keep it until that line reaches EOL.

```bash
git branch -d release/4.30.5
git push origin --delete release/4.30.5
```
