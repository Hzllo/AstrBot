# HaulBot Core Agent Guide

This repository owns the Python core and `dashboard/` WebUI. Read only the references needed for the current change.

## Required workflow

1. Run `git status --short --branch` and preserve existing changes. `main` is the official-source synchronization line; `master` is the HaulBot product baseline. Requirement code belongs on a `feat/` or `fix/` branch created from the latest product `master`.
2. Read [README.md](README.md), the relevant manifest and nearby code. Use the conditional references below before editing.
3. Keep the final requirement in one implementation. Unreleased branch code does not create a compatibility obligation; production migrations need evidence and a deletion plan.
4. Run unit tests, affected regressions and independent review. Fix failures on the requirement branch before integration. Git write operations follow the user's authorization; do not discard unrelated work.

## Load on demand

- **Branch creation, upstream sync, local setup, tests or release work:** [docs/development.md](docs/development.md).
- **Core implementation, path handling, helpers, docstrings or WebUI components:** read [coding standards](docs/development.md#dev-environment-tips) and [CONTRIBUTING.md](CONTRIBUTING.md).
- **WebUI navigation, first-use onboarding or UI labels:** [Chinese instructions](docs/zh/use/webui.md), [English instructions](docs/en/use/webui.md), and the WebUI checklist in [CONTRIBUTING.md](CONTRIBUTING.md).
- **HaulBot installation, data, branding or manual updates:** [中文](docs/zh/use/haulbot.md) and [English](docs/en/use/haulbot.md).
- **Plugin behavior:** start at [plugin development](docs/zh/dev/star/plugin-new.md) and load only the guide needed for the affected API.

Keep new comments and logs in English. Preserve `astrbot` technical contracts and upstream copyright. Store team instructions inside this repository, without personal absolute paths or dependencies on a parent workspace. Do not add generated report or SUMMARY files.
