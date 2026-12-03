# Python conventions

## Language and dependencies

- Target Python 3.12+ and the configured Ruff rules in `pyproject.toml`. Add precise parameter and
  return types to new or changed boundaries; keep third-party untyped data inside the adapter that
  understands it. Preserve existing type-checking configuration rather than weakening checks or
  importing another project's strictness requirements.
- Use Google-style docstrings for non-obvious functions, methods and parameters, with `Args`,
  `Returns` and `Raises` sections where relevant. Tool-facing docstrings are schema inputs: review
  their descriptions and parameter names with callers when changing tool behavior.
- Reuse the current adapter's HTTP client or SDK. Use timeouts, handle failed statuses and close
  owned clients. Do not replace the repository's clients with a new HTTP abstraction for one call.

## Async work and resource ownership

- Keep blocking filesystem, subprocess and CPU work out of async request/event handlers; reuse the
  nearby offloading pattern when necessary. Await async clients rather than nesting `asyncio.run`.
- Give background tasks an owner that retains, observes and cancels/drains them on shutdown.
  Preserve cancellation and release clients, files and processes in context managers or `finally`.
- Bound concurrency and retries for actual external limits. Retry only operations safe to repeat;
  surface exhausted attempts and partial results instead of reporting completion.
- Use existing database sessions, transactions and migrations under `astrbot/core/db/`. Preserve
  rollback and initialization semantics. Test schema changes against temporary databases, including
  existing-data behavior when a released baseline requires migration.

For batch-heavy workflows, measure the existing public operation before optimizing it. Size model input from declared context limits and verified request budgets, retaining all approved evidence when reducing requests through batching. Give independent I/O explicit concurrency and payload limits, preserve input order with indexed checkpoints, and save successful items as they finish so retries schedule only missing work. Keep dependent stages behind their prerequisites while isolating independent output failures; cancellation, identity changes and shutdown must stop and drain owned workers. Report completed work against a known total or `null` while it is unknown, distinguish transient transport retries from content correction, and verify call counts as well as elapsed time so faster execution does not hide duplicate work.

## Paths, configuration and platform behavior

- Use `pathlib.Path` for new path operations and the root/data/temp helpers in
  `astrbot/core/utils/astrbot_path.py`; plugins use the public data/plugin-data helpers exported by
  `astrbot/api/util/` when applicable.
  The helpers return strings: convert at the point a `Path` operation needs it, without wrapping
  every call. Keep source resources distinct from writable runtime data.
- Honor configured roots and the managed desktop runtime; do not assume the working directory,
  shell, drive separator or a writable installation directory. Consider Windows/macOS/Linux and
  arm64/x86 behavior for paths, processes and native dependencies.
- Extend the owning configuration/schema mechanism. Do not create another environment loader or
  hardcode credentials, user-home paths or deployment values.
- Keep `pyproject.toml` project version and `astrbot/__init__.py` version synchronized when changing
  versions. `VERSION` in `astrbot/core/config/default.py` derives from `astrbot.__version__`.

## Logging and errors

- Core uses `astrbot.core.logger`; plugins use `astrbot.api.logger` for plugin attribution. Reuse
  `astrbot.core.log.log_context` where the surrounding capability supplies platform context.
- Use the existing logger's `%s` parameters and stable `key=value` event fields. Include safe
  operation identifiers, outcome and elapsed time when they explain an external call or task.
  Summarize polling/high-volume work rather than logging every payload or idle iteration.
- Record unexpected failures with traceback at the owning boundary once. Propagate context with
  exception chaining; use expected validation/business errors without redundant traceback logs.
- For API responses use the current `ApiError`, `ok` and `error` mechanisms in
  `astrbot/dashboard/responses.py` and the existing auth/scope dependencies. Keep internal exception
  details and secrets out of user-facing errors.

## Verification

Add a focused behavior test for new non-trivial logic or a reproduced bug. Reuse `tests/conftest.py`
and fixtures, temporary roots/databases, and mocked clients; automated checks must not need real
model accounts, messaging accounts or personal data. Cover the affected error/cancellation path as
well as success when resource ownership changes. Use the Python commands and affected regression
matrix in the [development guide](../../../docs/development.md#verification-and-review).
