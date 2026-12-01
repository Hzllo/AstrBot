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

An explicit `ASTRBOT_SOURCE_DIR` in Desktop is a deliberate local-source override, not a required sibling checkout. Desktop's own development guide defines its clean-source and source-identity checks. Editing files inside Desktop's ignored `vendor/` directory is not how product changes are maintained.

Keep the technical `astrbot` Python namespace, plugin declarations, API routes, configuration keys and Desktop Bridge contracts unless a requirement explicitly changes them. Product-facing labels use HaulBot; attribution and license references keep the original project names. Packaged data lives in `~/.haulbot` without automatic migration of official `~/.astrbot` data.

## Verification and review

Run unit tests for changed behavior, then affected regression checks. Review the final diff independently for the requirement and coding standards, fix failures on the requirement branch, then repeat affected checks. Do not describe untested model accounts, plugin installs, OS versions or installers as accepted.

- Python: `uv run ruff format --check .`, `uv run ruff check .`, then focused `uv run pytest` cases for changed modules. Source paths/startup/distribution changes include `tests/test_haulbot_distribution.py`, `tests/test_main.py` and `tests/test_runtime_env.py`.
- Onboarding/authentication: include `tests/test_onboarding_eligibility.py` and relevant API/auth cases.
- WebUI: from `dashboard/`, run `node --test tests/*.test.mjs`, `pnpm i18n:check`, `pnpm typecheck` and `pnpm build` when affected. The build includes the matching Core version marker.
- Navigation, page structure or terminology: follow the bilingual instructions, screenshot and changelog checklist in [CONTRIBUTING.md](../CONTRIBUTING.md), then run `cd docs && pnpm docs:build`.

## Setup and implementation reference

## Setup commands

### Core

```
uv sync
uv run main.py
```

Exposed an API server on `http://localhost:6185` by default.

### Dashboard(WebUI)

```
cd dashboard
pnpm install # First time only. Use npm install -g pnpm if pnpm is not installed.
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

## Dev environment tips

### Basic

1. When modifying the WebUI, be sure to maintain componentization and clean code. Avoid duplicate code.
2. Do not add any report files such as xxx_SUMMARY.md.
3. After finishing, use `ruff format .` and `ruff check .` to format and check the code.
4. When committing, ensure to use conventional commits messages, such as `feat: add new agent for data analysis` or `fix: resolve bug in provider manager`.
5. Use **English** for all comments and logs.
6. For path handling, use `pathlib.Path` instead of string paths, and use `astrbot.core.utils.path_utils` to get the AstrBot data and temp directory.
7. When backend API routes, request/response schemas, or OpenAPI definitions change, regenerate the frontend API client by running `cd dashboard && pnpm generate:api`.
8. When updating the project version, keep `[project].version` in `pyproject.toml` and `__version__` in `astrbot/__init__.py` in sync. `VERSION` in `astrbot/core/config/default.py` should derive from `astrbot.__version__` instead of hardcoding a separate version string.
9. When designing WebUI dialogs, use `text-h3 pa-4 pb-0 pl-6` as the base class for dialog titles, and use `variant="text"` or `variant="tonal"` for dialog buttons.
10. Consider cross-platform compatibility (e.g., Windows, macOS, and Linux, as well as Arm64 and x86 CPU architectures) and compatibility with Python 3.12+.
11. When changing WebUI navigation, page structure, or terminology, update the affected instructions and screenshots in `docs/zh` and `docs/en` in the same PR. For renamed, moved, or merged entry points, include an old-to-new mapping in the relevant docs and changelog. Keep layout redesigns separate from feature additions where practical, and explain necessary navigation changes in the PR. See `CONTRIBUTING.md` for the review checklist.

### KISS and First Principles

Follow the KISS principle and reason from first principles during development. Start by identifying the real problem, required behavior, and smallest useful change before adding code. Do not pile on features, configuration switches, abstractions, dependencies, or compatibility layers unless they directly solve the current problem and have clear evidence of need.

Prefer the simplest implementation that is correct, maintainable, and consistent with the existing codebase. If a broader design seems attractive, reduce it to the essential behavior needed now and leave optional expansion for a later, explicit requirement.

### No Unnecessary Helpers

Prioritize inline implementation over abstraction. Avoid over-engineering and do not create helper functions unless absolutely necessary.

1. **Inline-First Rule**: If a logic block can be implemented directly within the main function without breaking overall readability, **do not** extract it into a new helper function.
2. **Strict Justification for Helpers**: You may only create a separate helper function if it meets at least one of these criteria:
   - **High Reuse**: The exact same logic is repeated across **3 or more** different locations.
   - **Extreme Complexity**: Inlining the logic makes the main function too long (e.g., >50 lines) or severely derails the main execution flow.
3. **No Fragmentation**: Do not split continuous linear logic (e.g., a single API call, simple form validation, or one-time data formatting) into tiny functions just for the sake of "clean code."
4. **Keep Context Compact**: Handle edge cases, error catching, and logging directly inside the main function block instead of offloading them.
5. **Refactoring Constraint**: When modifying existing code, do not alter the current function structure or extract code into new helpers unless the existing code already violates the complexity or reuse rules above.

### Mandatory Google-Style Docstrings
* **Comment the complex**: Add clear comments to any non-obvious function, method, or parameter.
* **Google Format**: All docstrings must strictly use the Google format (`Args:`, `Returns:`, `Raises:`).

#### Example:

```py
def calculate_metrics(user_id: int, force_refresh: bool = False) -> dict:
    """Brief description of the function.

    Args:
        user_id: Description of the ID.
        force_refresh: Description of the flag.

    Returns:
        Description of the returned dict.

    Raises:
        ValueError: Description of when this occurs.
    """
    # Inline implementation here...
```


## PR instructions

1. Title format: use conventional commit messages
2. Use English to write PR title and descriptions.

## Release versions

Use a short-lived `release/*` branch for each release. The release branch is the stabilization area for version bumps, changelog updates, release-blocking fixes, and final validation only. Do not add unrelated features or broad refactors to a release branch.

Prepare a release from a clean worktree with:

```bash
uv run python scripts/prepare_release.py 4.25.0
```

The script updates `pyproject.toml` and `astrbot/__init__.py`, creates `changelogs/v4.25.0.md`, runs the required Python checks, and prints the remaining steps. Use these flags when needed:

```bash
uv run python scripts/prepare_release.py 4.25.0 --generate-api-client
uv run python scripts/prepare_release.py 4.25.0 --dashboard-build
uv run python scripts/prepare_release.py 4.25.0 --commit --push
```

Open a PR from `release/4.25.0` to `master`. The PR title must use the conventional commit format, for example `chore: bump version to 4.25.0`. Only when release and tag publication are authorized, create and push the tag from the merged product commit:

```bash
git checkout master
git pull --ff-only origin master
git tag v4.25.0
git push origin v4.25.0
```

For one-off release candidate branches, delete the release branch after the tag is pushed and verified. For maintained release lines, use a branch such as `release/4.25` and keep it until that line reaches EOL.

```bash
git branch -d release/4.25.0
git push origin --delete release/4.25.0
```
