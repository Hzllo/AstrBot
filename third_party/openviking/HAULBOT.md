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
- Extend the original MCP endpoint for the single-owner desktop memory lifecycle and management.
- Deduplicate stable HaulBot source events in the native Session under its existing path lock.
- Recognize the real HaulBot memory-read tool in the original Experience lineage collector.
- Project successful MCP retrieval and ingestion events into the original usage audit for statistics.
- Preserve the original namespaces; the HaulBot host owns model binding, local runtime lifecycle
  and conversation capture.

`tests/haulbot/test_management.py` verifies the added management operations with the source-built
OpenViking runtime. Run it with that runtime on `PYTHONPATH` and `-o addopts=''` to keep its
checks separate from the upstream full-suite coverage settings. The host's automated checks live
under the repository's `tests/`.

Include this directory, its native source and licenses with the matching HaulBot source archive.
See the repository development guide for building and verification.
