# WebUI conventions

## Components, state and types

- Use the existing Vue 3, TypeScript, Vuetify, Vue Router and Pinia patterns in `dashboard/`.
  Follow adjacent component style; do not rewrite existing components just to switch API styles.
- Keep page-specific components, types and state close to their consumers. Shared components must
  not depend on a page's private store. Use Pinia for state shared across views, not every local ref.
- Reuse installed UI components and existing toast, confirmation, clipboard and runtime helpers
  before adding a dependency or parallel component. Dialog titles use `text-h3 pa-4 pb-0 pl-6`;
  dialog buttons use `variant="text"` or `variant="tonal"`.
- Prefer typed props, emits and API results. Narrow unknown boundary values instead of spreading
  `any` or type assertions through components. Keep business IDs/codes separate from display labels.
- Clean up listeners, timers and streams when their owner unmounts or changes. Protect asynchronous
  views from stale results; expose loading, empty and failure states and restore busy state on error.

## API and Desktop integration

- Use `src/api/v1.ts` and the shared clients in `src/api/http.ts` for existing API capabilities.
  Keep authentication, locale headers and error handling in that layer. Do not attach dashboard
  credentials to third-party URLs or duplicate token handling in individual components.
- Treat `src/api/generated/` as generated output. Update the backend/OpenAPI source and run
  `pnpm generate:api` from `dashboard/`; update the facade, callers and contract tests together.
- Reuse `src/utils/desktopRuntime.ts` and the established bridge contract for desktop-only behavior.
  Keep browser operation functional when the native bridge is absent. Preserve origin, session and
  plugin permission boundaries; hiding a button never substitutes for backend authorization.
- Use the current safe Markdown/HTML rendering and sanitization paths for untrusted content.
  Preserve keyboard access, focus behavior and accessible names when changing controls or dialogs.

## Internationalization and formatting

- Use this repository's composables in `src/i18n/composables.ts` and the owning feature files under
  `src/i18n/locales/`. Keep keys aligned across `zh-CN`, `en-US`, `ja-JP` and `ru-RU`; preserve
  interpolation parameters and semantic equivalence. Do not substitute a separate i18n instance.
- Translate labels, validation, confirmations, empty states and export headings at display time.
  Keep IDs, enum codes, API fields, filenames with contractual meaning and stored values stable.
  A locale switch should update text while preserving drafts, selection and in-progress work.
- Reuse existing date/number helpers and the product's timezone, unit and precision rules. Where no
  helper exists, use locale-aware platform formatting at the display boundary; do not feed formatted
  values back into API requests or calculations. Keep timestamp and monetary semantics explicit.
- Navigation, page structure and terminology changes follow the bilingual instructions, screenshots
  and changelog checklist in [CONTRIBUTING.md](../../../CONTRIBUTING.md#keep-webui-and-documentation-in-sync).

## Verification

Use existing `dashboard/tests/` Node tests for pure logic and contract regressions, then the i18n,
typecheck and build checks in the [development guide](../../../docs/development.md#verification-and-review).
Check changed flows in the browser for interaction, layout, language switching and keyboard behavior;
automated key checks alone do not establish that the page works.
