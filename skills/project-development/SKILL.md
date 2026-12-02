---
name: project-development
description: Apply HaulBot Core architecture, Python and Vue/TypeScript conventions when implementing or reviewing modules, APIs, plugins, persistence or WebUI changes in this repository.
---

# HaulBot Core development rules

Use this skill for repository development, not as a runtime agent skill. Branches, setup, verification
commands and releases belong to the [development guide](../../docs/development.md).

## Load by change

| Change | Required reference |
| --- | --- |
| Module placement, dependency direction, public API or cross-repository contracts | [Architecture](references/architecture.md) |
| Python code, async tasks, storage, paths, logging or backend tests | [Python](references/python.md) |
| Vue/TypeScript components, state, requests, translations, formatting or exports | [WebUI](references/webui.md) |

For a change spanning these boundaries, load each affected reference. Read the relevant manifest
and adjacent implementation before choosing a dependency or pattern.

## Shared implementation rules

- Identify the owning capability and its callers, tests, configuration and generated contracts before
  editing. Finish those affected surfaces together; keep unrelated cleanup separate.
- Start from the required behavior and the smallest complete change. Reuse an existing capability,
  then the standard library, then an installed dependency before adding one.
- Keep single-use, linear logic near its caller. Extract a helper or shared component when stable
  reuse or a distinct responsibility makes it clearer; avoid speculative layers and empty packages.
- Validate and normalize external input at its owning boundary, then pass typed contracts internally.
  Authorization, ownership and state-transition checks still run where the operation takes place.
- Catch errors to recover, translate at a boundary or release resources. Preserve useful context and
  let the responsible boundary record an unexpected failure once; do not turn failures into success.
- Write new comments, docstrings and logs in English. Explain non-obvious behavior and constraints,
  rather than narrating the code. User-facing text follows the affected UI's translation mechanism.
- Keep credentials in existing runtime configuration. Redact tokens, cookies and personal data from
  errors, logs, fixtures and documentation; do not dump complete requests, model prompts or responses.

## Maintain the rules

Keep stable decisions in the owning reference, feature plans in `docs/`, and commands in the
development guide. Link to the current source instead of copying a catalogue of helpers or versions.
Check relative links and examples against this repository. Team rules must work in an independent
clone without a parent workspace, another project's skills or a personal path.
