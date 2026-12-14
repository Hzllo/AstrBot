export function task(overrides = {}) {
  return {
    id: "initialization-1",
    status: "ready",
    stage: "ready",
    provider_id: "model-1",
    provider_name: "Fixture model",
    provider_available: true,
    account_name: "Fixture employee",
    created_at: "2026-12-03T08:00:00Z",
    updated_at: "2026-12-03T08:01:00Z",
    counts: Object.fromEntries(
      ["messages", "documents", "meetings"].map((kind) => [
        kind,
        { discovered: 3, fetched: 2, skipped: 1, failed: 0 },
      ]),
    ),
    progress: Object.fromEntries(
      ["analysis", "merge", "knowledge_base", "memory"].map(kind => [kind, { completed: 0, failed: 0, total: null }]),
    ),
    issues: [{ source: "documents", code: "SOURCE_UNAVAILABLE", count: 1 }],
    draft: {
      revision: "a".repeat(64),
      persona_prompt: "Use concise, clear work replies.",
      persona_error: null,
      knowledge: [],
      categories: ["Operations"],
      profile: [],
      work_topics: ["Delivery exceptions"],
      facts: [
        { id: "fact-1", text: "Prefers concise updates", source_ids: ["messages:1"], supported: true, as_of: null, status: "current" },
        { id: "fact-2", text: "A possible new responsibility", source_ids: ["messages:2"], supported: false, as_of: null, status: "uncertain" },
      ],
      examples: [{ text: "Please send the delivery time.", source_id: "messages:1" }],
      evidence: [{ source_id: "messages:1", title: "A work discussion", url: null, created_at: "2026-11-30T08:00:00Z", excerpt: "Please send the delivery time." }],
    },
    review: null,
    outputs: Object.fromEntries(
      ["persona", "knowledge_base", "memory"].map((kind) => [
        kind,
        { status: "pending", id: null, completed: 0, failed: 0, error: null },
      ]),
    ),
    can_apply: true,
    can_retry: false,
    can_use_collected: false,
    use_collected: false,
    window: { start: "2025-12-01T00:00:00+00:00", end: "2026-12-01T00:00:00+00:00", documents_outside_window: 2, documents_undated: 1 },
    ...overrides,
  };
}

export function status(currentTask = task()) {
  return {
    account: { authorized: true, name: "Fixture employee" },
    providers: [
      { id: "model-1", name: "First provider", model: "Fixture model" },
      { id: "model-2", name: "Second provider", model: "Another model" },
    ],
    memory: { state: "no_identity" },
    task: currentTask,
  };
}

