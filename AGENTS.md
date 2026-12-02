# HaulBot Core Agent Guide

This repository owns the Python core and `dashboard/` WebUI. Read only the references needed for the current change.

## Required workflow

1. Run `git status --short --branch` and preserve existing changes. `main` is the official-source synchronization line; `master` is the HaulBot product baseline. Requirement code belongs on a `feat/` or `fix/` branch created from the latest product `master`.
2. Read [README.md](README.md), the relevant manifest and nearby code. Use the conditional references below before editing.
3. Keep the final requirement in one implementation. Unreleased branch code does not create a compatibility obligation; production migrations need evidence and a deletion plan.
4. Run unit tests, affected regressions and independent review. Fix failures on the requirement branch before integration. Git write operations follow the user's authorization; do not discard unrelated work.

## Load on demand

- **Branch creation, upstream sync, local setup, tests or release work:** [docs/development.md](docs/development.md).
- **Module placement, dependencies or shared contracts:** read and follow the [project development skill](skills/project-development/SKILL.md) and its architecture reference.
- **Python implementation, async work, persistence, logging or tests:** read and follow the [project development skill](skills/project-development/SKILL.md) and its Python reference.
- **WebUI components, state, API calls, text, formatting or exports:** read and follow the [project development skill](skills/project-development/SKILL.md) and its WebUI reference.
- **WebUI navigation, first-use onboarding or UI labels:** [Chinese instructions](docs/zh/use/webui.md), [English instructions](docs/en/use/webui.md), and the WebUI checklist in [CONTRIBUTING.md](CONTRIBUTING.md).
- **HaulBot installation, data, branding or manual updates:** [中文](docs/zh/use/haulbot.md) and [English](docs/en/use/haulbot.md).
- **Plugin behavior:** start at [plugin development](docs/zh/dev/star/plugin-new.md) and load only the guide needed for the affected API.

Preserve `astrbot` technical contracts and upstream copyright. Store team instructions inside this repository, without personal absolute paths or dependencies on a parent workspace. Keep durable coding rules in the project development skill and workflows in `docs/development.md`; update the owning reference instead of duplicating it. Do not add generated report or SUMMARY files.
