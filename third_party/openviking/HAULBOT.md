# OpenViking source in HaulBot

This directory contains the original OpenViking core source copied from the exact revision in
[UPSTREAM.json](UPSTREAM.json). Copyright notices and the upstream [AGPL-3.0 license](LICENSE)
are retained. HaulBot builds this source; a separately downloaded OpenViking Python distribution
is not the product's runtime implementation.

The copied components include the Python core, its CLI support, native vector engine, Rust
filesystem, native dependencies, and build tooling. VikingBot, Studio, examples and benchmarks
are outside this product requirement. The original storage, retrieval, compilation and memory
extraction implementations remain here.

HaulBot changes:

- Package the core without the separate VikingBot application assets.
- Accept a Desktop-verified native-only `OV_PREBUILT_NATIVE_DIR` during wheel builds,
  validating required extensions and rejecting symlinks or extra files while packaging current Python sources.
- Extend the original MCP endpoint for the single-owner desktop memory lifecycle and management.
- Deduplicate stable HaulBot source events in the native Session under its existing path lock.
- Managed ingestion replay proves one original archive from the actual message IDs, ready
  Phase 1 metadata and raw-message checksum,
  returning its durable status and receipt even after Task expiry. Missing or ambiguous evidence
  is an explicit failure; it never infers completion from an empty deduplicated session or uses
  the latest unrelated task. Ordinary capture retries one original turn, while initialization
  and explicit remember use an individual stable batch session. A replay spanning separate
  original archives is rejected rather than being represented by an incorrect single receipt.
- Resolve retained task references through the owner-only `tasks.receipts` management operation.
  It reads the source session's original Phase 1 or recovery task IDs and verifies archived
  message identities and their original checksum. Pending, completed and failed receipts survive
  Task expiry; missing or ambiguous evidence fails explicitly. This read-only operation neither
  resubmits messages nor changes memory or conversation data.
- Recognize the real HaulBot memory-read tool in the original Experience lineage collector.
- Project successful MCP retrieval and ingestion events into the original usage audit for statistics.
- Support ordinary API-key OpenAI Responses models as the native `openai-responses` provider.
  It uses the configured API endpoint, key, headers and timeout with the existing OpenAI clients;
  no Codex login or protocol fallback is involved. Text, image and structured JSON extraction
  preserve output limits, generation settings, tool choices and actual token usage. Failed,
  incomplete, refused or empty responses are errors rather than successful extractions.
- Preserve the original namespaces; the HaulBot host owns model binding, local runtime lifecycle
  and conversation capture.

`tests/haulbot/test_management.py` verifies the added management operations with the source-built
OpenViking runtime. Run it with that runtime on `PYTHONPATH` and `-o addopts=''` to keep its
checks separate from the upstream full-suite coverage settings. The host's automated checks live
under the repository's `tests/`.

`tests/haulbot/test_responses_vlm.py` checks the real VLM configuration, factory and OpenAI SDK
against an in-memory HTTP transport. It covers synchronous/asynchronous Responses requests,
structured extraction, image and tool conversion, generation settings, usage details and errors
without a model account or network requests. Run it with the same runtime dependencies and
`-o addopts=''`.

Include this directory, its native source and licenses with the matching HaulBot source archive.
See the repository development guide for building and verification.
