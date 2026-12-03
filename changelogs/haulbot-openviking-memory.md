# HaulBot — OpenViking long-term memory

- Added **Long-term Memory** to Extensions, below **Future Tasks** and above **System Settings**. The native HaulBot page shows runtime status, the enable switch, model profile and shared embedding model.
- Added Statistics, Filesystem, Arranger, Retrieval and Agent Experience tabs. Statistics use actual context counts, token usage, retrieval totals and activity. Retrieval supports find/search/grep/glob with scope, type and result limits.
- Added file editing/import with revision checks and confirmed deletion; Arranger source validation, tool synchronization and fixed-argument context nodes with result previews; experience content, actual outcome data and source trajectories.
- The MCP list shows managed OpenViking status and its three host memory tools, with a link to Long-term Memory settings. The built-in service cannot be changed through ordinary MCP controls.
- New knowledge bases preselect the bundled local 512-dimensional embedding provider. Existing knowledge bases retain their provider bindings, and turning memory off does not disable knowledge-base embeddings.
- Removed the Knowledge Bases introduction and legacy-view links.
- Built-in system plugins stay enabled and cannot be disabled or removed through the UI or API.
- Reused HaulBot login, components, generated API clients and all four WebUI languages. No second OpenViking login or embedded Studio interface is required.
- Virtual persona initialization selects a configured chat model directly and saves persona, work knowledge base and shared memory resources. **Review and save** and **Generate and save collected data** replace the profile-targeted application flow; each bot enables generated resources in its existing configuration. Read failures remain visible, saved material can continue after selecting a model, and retries preserve completed results.

| Previous entry | Current entry |
| --- | --- |
| No local long-term memory entry | Extensions → Long-term Memory, the next item after Future Tasks |
| Knowledge Base → Create → manually choose an embedding model | The built-in local model is preselected; another configured provider can still be chosen |

See the Chinese and English WebUI guides for setup, states, file operations, context sources and experience provenance. Target-platform installers and model quality require their own release validation.
