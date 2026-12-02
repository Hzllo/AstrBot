# Architecture and ownership

## Place changes by responsibility

| Location | Responsibility |
| --- | --- |
| `astrbot/dashboard/api/` | HTTP parsing, schema validation, authentication/scopes and response mapping |
| `astrbot/dashboard/schemas.py`, `astrbot/dashboard/responses.py` | Existing request/response contracts and response envelopes |
| `astrbot/dashboard/services/` | Dashboard use cases and orchestration of Core capabilities |
| `astrbot/core/` | Agent execution, sessions, providers, platforms, plugins and other owned capabilities |
| `astrbot/core/db/` | Database contracts, persistence implementations and migrations |
| `astrbot/api/` | Public plugin-facing API; preserve established imports and registration contracts |
| `astrbot/builtin_stars/` | Bundled plugin behavior using the plugin API |
| `dashboard/src/` | Vue WebUI; presentation, interaction and frontend state |

Follow an existing capability's internal layout. This is not a request to move existing code or
introduce a parallel framework. For new API work use the current FastAPI API/service path; existing
Quart routes and adapters do not justify adding a second implementation of a new endpoint.

## Dependencies and contracts

- Routes delegate use cases to services; services use the owning Core capability or database
  interface. Keep HTTP request objects and frontend presentation out of reusable Core logic.
- Core capabilities do not import dashboard routes/services. Keep integration-specific SDK details
  inside their provider/platform/plugin adapter, using the current interfaces for callers.
- Reuse database operations through their owning store/interface. Keep SQL and ORM details out of
  routes and WebUI payloads; use explicit boundary schemas for fields that may leave the process.
- Add a public plugin export only when consumers need it. Review import paths, tool schemas,
  configuration keys and plugin discovery before changing a shared contract.
- Backend API changes reach schemas, routes, services, `openspec/openapi-v1.yaml`, generated clients,
  `dashboard/src/api/v1.ts` and affected tests as applicable. Regeneration and checks are described in
  the [development guide](../../../docs/development.md#verification-and-review).

## Core and Desktop boundary

This repository owns Core and its matching WebUI. Native windows, tray, runtime packaging, source
attestation and installers belong to [HaulBot Desktop](https://github.com/Hzllo/HaulBot-desktop).
Coordinate both sides when changing Desktop Bridge, authentication, runtime environment or bundle
identity; an independent clone must not require a sibling checkout. The build and technical naming
contract is maintained in the [development guide](../../../docs/development.md#desktop-build-contract).
