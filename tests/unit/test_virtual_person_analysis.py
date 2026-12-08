"""Evidence-grounded topic, persona, style and memory extraction."""

import copy
import json

import pytest

from astrbot.dashboard.services import virtual_person_analysis as analysis


def source(identifier, text, *, owner=True, automation=False, context=None, offset=0):
    return {
        "source_id": identifier,
        "kind": "messages",
        "title": "Same display title",
        "text": text,
        "url": None,
        "created_at": "2025-01-01T00:00:00+00:00",
        "modified_at": None,
        "sender_id": "owner" if owner else "peer",
        "owner_authored": owner,
        "automation": automation,
        "context_id": context,
        "offset": offset,
    }


def empty_note():
    return {key: [] for key in ("knowledge", "profile", "style", "memories")}


def claim(
    text="Handles appointments", refs=None, *, kind=None, status="current", as_of=None
):
    result = {
        "text": text,
        "source_ids": refs or ["own-1"],
        "as_of": as_of,
        "status": status,
    }
    if kind is not None:
        result["kind"] = kind
    return result


def temporal_note(kind, statements):
    note = empty_note()
    if kind == "knowledge":
        note[kind] = [
            {
                "title": "Warehouse operations",
                "scope": "Work",
                "sections": [
                    {"heading": f"Section {index}", **item}
                    for index, item in enumerate(statements)
                ],
            }
        ]
    elif kind == "profile":
        note[kind] = [{**item, "kind": "responsibility"} for item in statements]
    else:
        note[kind] = statements
    return note


def consolidation_statement(candidate, **changes):
    item = copy.deepcopy(candidate["value"])
    if candidate["kind"] == "knowledge":
        item = item["sections"][0]
    item.pop("source_ids")
    item.update(input_ids=[candidate["id"]], **changes)
    return item


@pytest.fixture
def sources():
    return [
        source("own-1", "Keep it brief. I handle appointments.", context="chat-a"),
        source("own-2", "Please state the decision directly.", context="chat-a"),
        source(
            "peer", "Appointment requests need a date.", owner=False, context="chat-a"
        ),
        source(
            "auto", "Automated appointment reminder.", automation=True, context="chat-a"
        ),
    ]


@pytest.fixture
def note():
    return {
        "knowledge": [
            {
                "title": "Appointment requests",
                "scope": "Work",
                "sections": [
                    {
                        "heading": "Required information",
                        **claim(
                            "A request needs an appointment date.", ["peer", "own-1"]
                        ),
                    }
                ],
            }
        ],
        "profile": [claim(kind="responsibility")],
        "style": [
            {
                "trait": "Concise and direct",
                "scope": "Work",
                "examples": [
                    {"source_id": "own-1", "quote": "Keep it brief."},
                    {
                        "source_id": "own-2",
                        "quote": "Please state the decision directly.",
                    },
                ],
            }
        ],
        "memories": [claim("Handles appointments")],
    }


@pytest.mark.parametrize("fence", [None, "json", "JSON", ""])
def test_new_schema_accepts_exact_evidence_and_a_complete_json_fence(
    note, sources, fence
):
    text = json.dumps(note, ensure_ascii=False)
    if fence is not None:
        text = f"```{fence}\r\n{text}\r\n```"
    parsed = analysis.parse_analysis(text, sources)
    assert parsed["profile"] == note["profile"]
    assert parsed["knowledge"][0]["sections"][0]["source_ids"] == ["own-1", "peer"]
    assert parsed["style"] == note["style"]


def test_noise_and_material_without_owner_evidence_can_produce_empty_arrays(sources):
    assert analysis.parse_analysis(json.dumps(empty_note()), sources) == empty_note()
    draft = analysis.build_draft([], sources)
    assert draft["persona_prompt"] == "" and draft["knowledge"] == []
    assert draft["facts"] == [] and draft["evidence"] == []


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_fence_keeps_unicode_inside_evidenced_strings(note, sources, separator):
    note["profile"][0]["text"] = f"Concise{separator}replies."
    text = json.dumps(note, ensure_ascii=False)
    assert (
        analysis.parse_analysis(f"```json\n{text}\n```", sources)["profile"][0]["text"]
        == note["profile"][0]["text"]
    )


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "[]",
        "{} {}",
        '{"knowledge":',
        '{"persona_prompt":"An obsolete response"}',
    ],
)
def test_invalid_or_obsolete_model_shapes_are_rejected(value, sources):
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_analysis(value, sources)


@pytest.mark.parametrize("field", ["knowledge", "profile", "style", "memories"])
def test_null_arrays_are_rejected(field, sources):
    value = empty_note()
    value[field] = None
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_analysis(json.dumps(value), sources)


@pytest.mark.parametrize("field", ["profile", "memories"])
@pytest.mark.parametrize(
    "refs", [["invented"], ["peer"], ["own-1", "peer"], ["own-1", "auto"]]
)
def test_personal_facts_require_all_sources_to_be_owner_authored(field, refs, sources):
    value = empty_note()
    value[field] = [claim(refs=refs, kind="identity" if field == "profile" else None)]
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_analysis(json.dumps(value), sources)


@pytest.mark.parametrize(
    "reference,quote",
    [
        ("peer", "Appointment requests need a date."),
        ("auto", "Automated appointment reminder."),
        ("own-1", "An invented excerpt"),
    ],
)
def test_style_does_not_accept_foreign_automated_or_invented_quotes(
    reference, quote, sources
):
    value = empty_note()
    value["style"] = [
        {
            "trait": "Direct",
            "scope": "",
            "examples": [{"source_id": reference, "quote": quote}],
        }
    ]
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_analysis(json.dumps(value), sources)


def test_single_source_style_keeps_samples_without_generalizing(sources):
    value = empty_note()
    value["style"] = [
        {
            "trait": "Always concise",
            "scope": "Work",
            "examples": [
                {"source_id": "own-1", "quote": "Keep it brief."},
                {"source_id": "own-1", "quote": "I handle appointments."},
            ],
        }
    ]
    result = analysis.parse_analysis(json.dumps(value), sources)
    assert result["style"][0]["trait"] == ""
    assert {tuple(item.items()) for item in result["style"][0]["examples"]} == {
        tuple(item.items()) for item in value["style"][0]["examples"]
    }


@pytest.mark.parametrize("quote", ["Keep it brief.", "brief. I handle"])
def test_verbatim_lookup_uses_all_visible_fragments_of_the_same_source(
    note, sources, quote
):
    first, second = "Keep it brief.", " I handle appointments."
    fragments = [
        source("own-1", first),
        source("own-1", second, offset=len(first)),
        sources[1],
        sources[2],
    ]
    note["style"][0]["examples"][0]["quote"] = quote
    result = analysis.parse_analysis(json.dumps(note), fragments)
    assert result["style"][0]["examples"][0]["quote"] == quote


@pytest.mark.parametrize(
    "field,value",
    [
        ("as_of", "2025-02-30"),
        ("as_of", "tomorrow"),
        ("status", "probably"),
        ("kind", "personality_diagnosis"),
    ],
)
def test_invalid_temporal_and_profile_categories_are_rejected(field, value, sources):
    result = empty_note()
    result["profile"] = [claim(kind="identity")]
    result["profile"][0][field] = value
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_analysis(json.dumps(result), sources)


def test_normalization_keeps_actual_context_and_does_not_derive_it_from_title():
    item = source("one", "Fixture text", context="real-chat", offset=7)
    normalized = analysis.normalize_material(item, "messages", "owner")
    assert normalized["context_id"] == "real-chat" and normalized["offset"] == 7
    del item["context_id"]
    assert analysis.normalize_material(item, "messages", "owner")["context_id"] is None


def test_normalization_keeps_message_conversation_fields_only_for_messages():
    item = source("one", "Fixture text", context="fixture-chat")
    item.update(
        chat_type="group",
        chat_name="  Fixture project group ",
        sender_name="Fixture Peer",
        thread_id="omt_fixture",
        parent_id="",
        peer_id="ou_fixture_peer",
    )
    normalized = analysis.normalize_material(item, "messages", "owner")
    assert {
        key: normalized[key]
        for key in (
            "chat_type",
            "chat_name",
            "sender_name",
            "thread_id",
            "parent_id",
            "peer_id",
        )
    } == {
        "chat_type": "group",
        "chat_name": "Fixture project group",
        "sender_name": "Fixture Peer",
        "thread_id": "omt_fixture",
        "parent_id": None,
        "peer_id": "ou_fixture_peer",
    }
    item["chat_type"] = "topic"
    assert analysis.normalize_material(item, "messages", "owner")["chat_type"] is None
    document = {**item, "kind": "documents"}
    normalized = analysis.normalize_material(document, "documents", "owner")
    assert "chat_name" not in normalized and "sender_name" not in normalized


def test_collection_stats_count_coverage_without_source_content():
    group = {
        **source("m1", "Fixture group body", context="chat-a"),
        "chat_type": "group",
        "chat_name": "Fixture Room",
        "sender_name": "Fixture Peer",
        "thread_id": "thread-1",
        "parent_id": None,
    }
    private = {
        **source("m2", "Fixture private body", context="chat-b"),
        "chat_type": "p2p",
        "chat_name": None,
        "sender_name": None,
        "thread_id": None,
        "parent_id": "parent-1",
        "peer_id": "ou_fixture_peer",
    }
    unnamed = {**group, "source_id": "m3", "chat_name": None, "thread_id": None}
    document = {**source("d1", "Fixture document body"), "kind": "documents"}
    materials = [group, private, unnamed, document]

    stats = analysis.collection_stats(materials)

    assert stats["sources"] == {"messages": 3, "documents": 1, "meetings": 0}
    assert stats["text_chars"] == sum(len(item["text"]) for item in materials)
    assert stats["message_chars"] == stats["text_chars"] - len(document["text"])
    assert stats["chat"] == {"group": 2, "p2p": 1, "unknown": 0, "group_ratio": 0.6667}
    assert stats["coverage"] == {
        "chat_name_in_group": 0.5,
        "sender_name": 0.6667,
        "thread_id": 0.3333,
        "parent_id": 0.3333,
        "peer_id_in_p2p": 1.0,
    }
    windows = len(analysis.analysis_plan(analysis.analysis_parts(materials)))
    assert stats["extraction_windows"] == stats["min_model_calls"] == windows == 1
    rendered = json.dumps(stats)
    for item in materials:
        for field in (
            "text",
            "chat_name",
            "sender_name",
            "source_id",
            "context_id",
            "peer_id",
        ):
            if item.get(field):
                assert item[field] not in rendered
    assert analysis.collection_stats([])["extraction_windows"] == 0


def test_parts_sort_real_contexts_by_time_and_keep_exact_source_ids():
    later = source("later", "Later", context="chat-a")
    earlier = source("earlier", "Earlier", context="chat-a")
    earlier["created_at"] = "2024-12-31T23:00:00+00:00"
    peer = source("other-chat", "Other", context="chat-b")
    unknown = source("unknown", "Unknown")
    parts = analysis.analysis_parts([later, peer, unknown, earlier])
    identifiers = [item["source_id"] for item in parts]
    assert identifiers.index("earlier") + 1 == identifiers.index("later")
    assert (
        next(item for item in parts if item["source_id"] == "unknown")["context_id"]
        is None
    )
    assert set(identifiers) == {
        item["source_id"] for item in [later, earlier, peer, unknown]
    }


def test_batch_budget_preserves_source_text_and_carries_bounded_real_context():
    materials = [
        source(f"source-{index}", '正文"\\\n' * 1400, context="chat-a")
        for index in range(20)
    ]
    batches = analysis.analysis_batches(materials)
    assert all(
        len(json.dumps({"materials": batch}, ensure_ascii=False, separators=(",", ":")))
        <= analysis.ANALYSIS_CHARS
        for batch in batches
    )
    for material in materials:
        primary = {
            part["offset"]: part["text"]
            for batch in batches
            for part in batch
            if part["source_id"] == material["source_id"]
            and not part.get("context_only")
        }
        assert (
            "".join(primary[offset] for offset in sorted(primary)) == material["text"]
        )
    assert any(part.get("context_only") for batch in batches[1:] for part in batch)
    unknown = [{**item, "context_id": None} for item in materials]
    assert not any(
        part.get("context_only")
        for batch in analysis.analysis_batches(unknown)
        for part in batch
    )


def test_declared_context_and_saved_plans_are_validated():
    assert analysis.analysis_budget(0) == 64000
    assert analysis.analysis_budget(131072) == 64000
    assert 0 < analysis.analysis_budget(32768) < 32768 - 12000
    with pytest.raises(ValueError):
        analysis.analysis_budget(8192)
    for counts in ([0, 2], [-1, 3], [True, 1], [1], [3]):
        with pytest.raises(ValueError):
            analysis.analysis_batches([source("one", "x" * 12000)], plan=counts)


def test_candidate_ids_ignore_provenance_but_keep_temporal_distinctions():
    first, second = empty_note(), empty_note()
    first["memories"] = [claim(refs=["own-1"], as_of="2024-01-01")]
    second["memories"] = [
        claim(refs=["own-2"], as_of="2024-01-01"),
        claim(refs=["own-2"], as_of="2025-01-01"),
    ]
    candidates = analysis.flatten_candidates([first, second])
    assert len(candidates) == 2
    assert candidates == analysis.flatten_candidates([second, first])
    old = next(item for item in candidates if item["value"]["as_of"] == "2024-01-01")
    assert old["value"]["source_ids"] == ["own-1", "own-2"]


def test_consolidation_uses_candidate_ids_and_expands_exact_original_sources(note):
    candidates = analysis.flatten_candidates([note])
    payload = analysis.consolidation_payload(candidates)
    serialized = json.dumps(payload)
    assert all(
        identifier not in serialized for identifier in ("own-1", "own-2", "peer")
    )
    value = empty_note()
    for candidate in candidates:
        kind, content = candidate["kind"], copy.deepcopy(candidate["value"])
        if kind == "knowledge":
            for section in content["sections"]:
                section.pop("source_ids")
                section["input_ids"] = [candidate["id"]]
        elif kind == "style":
            content.pop("examples")
            content["input_ids"] = [candidate["id"]]
        else:
            content.pop("source_ids")
            content["input_ids"] = [candidate["id"]]
        value[kind].append(content)
    merged = analysis.parse_consolidation(json.dumps(value), candidates)
    assert merged == candidates


@pytest.mark.parametrize("invalid", ["unknown", "wrong_kind", "missing_coverage"])
def test_consolidation_rejects_unknown_cross_kind_and_missing_inputs(invalid):
    value = empty_note()
    value["memories"] = [claim()]
    candidates = analysis.flatten_candidates([value])
    output = empty_note()
    if invalid != "missing_coverage":
        target = "profile" if invalid == "wrong_kind" else "memories"
        item = claim(kind="identity" if target == "profile" else None)
        item.pop("source_ids")
        item["input_ids"] = [
            "invented" if invalid == "unknown" else candidates[0]["id"]
        ]
        output[target] = [item]
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_consolidation(json.dumps(output), candidates)


def test_consolidation_keeps_conflicting_dated_history_instead_of_last_wins():
    value = empty_note()
    value["memories"] = [
        claim("Works in warehouse", as_of="2024-01-01"),
        claim("Works in dispatch", as_of="2025-01-01"),
    ]
    candidates = analysis.flatten_candidates([value])
    merged = empty_note()
    merged["memories"] = [
        {
            "text": "Works in dispatch",
            "as_of": "2025-01-01",
            "status": "current",
            "input_ids": [item["id"] for item in candidates],
        }
    ]
    with pytest.raises(analysis.AnalysisValidationError, match="incomplete_coverage"):
        analysis.parse_consolidation(json.dumps(merged), candidates)
    merged["memories"] = [
        {
            "text": item["value"]["text"],
            "as_of": item["value"]["as_of"],
            "status": "historical"
            if item["value"]["as_of"] == "2024-01-01"
            else "current",
            "input_ids": [item["id"]],
        }
        for item in candidates
    ]
    result = analysis.parse_consolidation(json.dumps(merged), candidates)
    assert {item["value"]["as_of"] for item in result} == {"2024-01-01", "2025-01-01"}
    assert {item["value"]["status"] for item in result} == {"historical", "current"}


def test_consolidation_can_reuse_literal_dates_but_cannot_invent_them():
    note = empty_note()
    note["memories"] = [claim("Began dispatch work on 2025-01-01")]
    candidates = analysis.flatten_candidates([note])
    merged = empty_note()
    merged["memories"] = [
        {
            "text": "Began dispatch work",
            "as_of": "2025-01-01",
            "status": "historical",
            "input_ids": [candidates[0]["id"]],
        }
    ]
    assert (
        analysis.parse_consolidation(json.dumps(merged), candidates)[0]["value"][
            "as_of"
        ]
        == "2025-01-01"
    )
    merged["memories"][0]["as_of"] = "2027-01-01"
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_consolidation(json.dumps(merged), candidates)


def test_consolidation_cannot_change_a_profile_category():
    note = empty_note()
    note["profile"] = [claim(kind="responsibility")]
    candidates = analysis.flatten_candidates([note])
    merged = empty_note()
    merged["profile"] = [
        {
            "kind": "capability",
            "text": "Handles appointments",
            "as_of": None,
            "status": "current",
            "input_ids": [candidates[0]["id"]],
        }
    ]
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_consolidation(json.dumps(merged), candidates)


@pytest.mark.parametrize("kind", ["knowledge", "profile", "memories"])
@pytest.mark.parametrize(
    "original_status,promoted_status",
    [("uncertain", "current"), ("uncertain", "historical"), ("historical", "current")],
)
def test_consolidation_cannot_promote_referenced_uncertain_or_historical_evidence(
    kind, original_status, promoted_status
):
    candidates = analysis.flatten_candidates(
        [temporal_note(kind, [claim(status=original_status)])]
    )
    merged = temporal_note(
        kind, [consolidation_statement(candidates[0], status=promoted_status)]
    )
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_consolidation(json.dumps(merged), candidates)


@pytest.mark.parametrize("kind", ["knowledge", "profile", "memories"])
def test_consolidation_requires_every_literal_input_date_across_split_outputs(kind):
    candidates = analysis.flatten_candidates(
        [
            temporal_note(
                kind,
                [
                    claim(
                        "Warehouse role since 2024-01-01; dispatch role since 2025-01-01"
                    )
                ],
            )
        ]
    )
    merged = temporal_note(
        kind,
        [
            consolidation_statement(
                candidates[0], text="Dispatch role", as_of="2025-01-01"
            )
        ],
    )
    with pytest.raises(analysis.AnalysisValidationError, match="incomplete_coverage"):
        analysis.parse_consolidation(json.dumps(merged), candidates)
    merged = temporal_note(
        kind,
        [
            consolidation_statement(
                candidates[0],
                text="Warehouse role",
                as_of="2024-01-01",
                status="historical",
            ),
            consolidation_statement(
                candidates[0], text="Dispatch role", as_of="2025-01-01"
            ),
        ],
    )
    accepted = analysis.parse_consolidation(json.dumps(merged), candidates)
    dated = [
        item
        for candidate in accepted
        for item in (
            candidate["value"]["sections"]
            if kind == "knowledge"
            else [candidate["value"]]
        )
    ]
    assert {item["as_of"] for item in dated} == {"2024-01-01", "2025-01-01"}


@pytest.mark.parametrize("kind", ["knowledge", "profile", "memories"])
def test_consolidation_cannot_invent_a_literal_date_in_output_text(kind):
    candidates = analysis.flatten_candidates(
        [temporal_note(kind, [claim("Warehouse role since 2024-01-01")])]
    )
    merged = temporal_note(
        kind,
        [
            consolidation_statement(
                candidates[0],
                text="Warehouse role since 2024-01-01; dispatch role since 2027-01-01",
            )
        ],
    )
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_consolidation(json.dumps(merged), candidates)


@pytest.mark.parametrize("kind", ["knowledge", "profile", "memories"])
def test_literal_dates_next_to_chinese_are_preserved_without_requiring_invalid_dates(
    kind,
):
    candidates = analysis.flatten_candidates(
        [
            temporal_note(
                kind,
                [
                    claim(
                        "曾于2025-01-01负责仓库，原记录另含无效日期2024-02-30。",
                        status="historical",
                    )
                ],
            )
        ]
    )
    merged = temporal_note(
        kind,
        [consolidation_statement(candidates[0], text="曾负责仓库", as_of="2025-01-01")],
    )
    result = analysis.parse_consolidation(json.dumps(merged), candidates)
    statement = result[0]["value"]
    if kind == "knowledge":
        statement = statement["sections"][0]
    assert statement["as_of"] == "2025-01-01"
    assert statement["status"] == "historical"


@pytest.mark.parametrize("kind", ["profile", "memories"])
def test_consolidation_keeps_current_evidence_separate_from_old_and_uncertain_claims(
    kind,
):
    candidates = analysis.flatten_candidates(
        [
            temporal_note(
                kind,
                [
                    claim(
                        "Old warehouse role", as_of="2024-01-01", status="historical"
                    ),
                    claim("Current dispatch role", refs=["own-2"], as_of="2025-01-01"),
                    claim("Possible management role", status="uncertain"),
                ],
            )
        ]
    )
    merged = temporal_note(
        kind, [consolidation_statement(candidate) for candidate in candidates]
    )
    accepted = analysis.parse_consolidation(json.dumps(merged), candidates)
    assert {candidate["value"]["status"] for candidate in accepted} == {
        "historical",
        "current",
        "uncertain",
    }
    merged = temporal_note(
        kind,
        [
            {
                "text": "2024-01-01 warehouse role; current dispatch role",
                "as_of": "2025-01-01",
                "status": "current",
                "input_ids": [candidate["id"] for candidate in candidates],
            }
        ],
    )
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_consolidation(json.dumps(merged), candidates)


def test_knowledge_candidates_are_atomic_with_precise_dates_statuses_and_sources(
    sources,
):
    note = temporal_note(
        "knowledge",
        [
            claim("Current dispatch procedure", refs=["own-1"]),
            claim(
                "Past warehouse procedure",
                refs=["own-2"],
                as_of="2024-01-01",
                status="historical",
            ),
            claim("Possible management procedure", refs=["peer"], status="uncertain"),
        ],
    )
    candidates = analysis.flatten_candidates([note])
    assert len(candidates) == 3
    assert all(len(candidate["value"]["sections"]) == 1 for candidate in candidates)
    merged = temporal_note(
        "knowledge", [consolidation_statement(candidate) for candidate in candidates]
    )
    accepted = analysis.parse_consolidation(json.dumps(merged), candidates)
    draft = analysis.build_draft(accepted, sources)
    assert len(draft["knowledge"]) == 1
    actual = {
        section["text"]: (section["source_ids"], section["status"])
        for section in draft["knowledge"][0]["sections"]
    }
    assert actual == {
        "Current dispatch procedure": (["own-1"], "current"),
        "Past warehouse procedure": (["own-2"], "historical"),
        "Possible management procedure": (["peer"], "uncertain"),
    }


def test_visible_fragments_do_not_invent_missing_text_between_offsets(note, sources):
    fragments = [
        source("own-1", "Keep it brief."),
        source("own-1", " I handle appointments.", offset=100),
        sources[1],
        sources[2],
    ]
    note["style"][0]["examples"][0]["quote"] = "brief. I handle"
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_analysis(json.dumps(note), fragments)


def test_unknown_knowledge_references_are_not_repaired(note, sources):
    note["knowledge"][0]["sections"][0]["source_ids"] = ["peer-typo"]
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_analysis(json.dumps(note), sources)


def test_draft_keeps_all_facets_facts_and_examples_without_a_final_summary_limit():
    note = empty_note()
    note["profile"] = [
        claim(f"Responsibility {index}: " + "x" * 280, kind="responsibility")
        for index in range(50)
    ]
    note["memories"] = [claim(f"Fact {index}") for index in range(1001)]
    note["style"] = [
        {
            "trait": "",
            "scope": "",
            "examples": [
                {"source_id": "own-1", "quote": f"Sample {index}"}
                for index in range(101)
            ],
        }
    ]
    draft = analysis.build_draft(
        analysis.flatten_candidates([note]),
        [source("own-1", "\n".join(f"Sample {index}" for index in range(101)))],
        "en-US",
    )
    assert len(draft["facts"]) == 1001 and len(draft["examples"]) == 101
    assert "Responsibility 0:" in draft["persona_prompt"]
    assert "Responsibility 49:" in draft["persona_prompt"]
    assert len(draft["persona_prompt"]) > 12000
    assert "Responsibilities" in draft["persona_prompt"]


def test_persona_overflow_is_independent_from_knowledge_and_memory(note, sources):
    note["profile"] = [
        claim(f"Facet {index}: " + "x" * 2000, kind="work_context")
        for index in range(20)
    ]
    draft = analysis.build_draft(analysis.flatten_candidates([note]), sources)
    assert (
        draft["persona_error"] == "PERSONA_TOO_LARGE" and draft["persona_prompt"] == ""
    )
    assert draft["knowledge"] and draft["facts"]


def test_uncertain_profile_stays_reviewable_without_becoming_persona_assertions(
    sources,
):
    note = empty_note()
    note["profile"] = [
        claim(
            "Possibly manages all operations", kind="responsibility", status="uncertain"
        )
    ]
    draft = analysis.build_draft(analysis.flatten_candidates([note]), sources)
    assert draft["profile"] == note["profile"]
    assert draft["persona_prompt"] == "" and draft["responsibilities"] == []


@pytest.mark.parametrize(
    "locale,heading", [("zh-CN", "工作职责"), ("en-US", "Responsibilities")]
)
def test_persona_headings_follow_core_locale(sources, locale, heading):
    note = empty_note()
    note["profile"] = [claim(kind="responsibility")]
    draft = analysis.build_draft(analysis.flatten_candidates([note]), sources, locale)
    assert f"## {heading}" in draft["persona_prompt"]


def test_knowledge_has_stable_topic_identity_and_evidence_only_for_referenced_sources(
    note, sources
):
    first = analysis.build_draft(
        analysis.flatten_candidates([note]),
        sources + [source("unused", "Never referenced")],
    )
    changed = copy.deepcopy(note)
    changed["knowledge"][0]["sections"][0]["text"] += " Include the timezone."
    second = analysis.build_draft(analysis.flatten_candidates([changed]), sources)
    assert first["knowledge"][0]["id"] == second["knowledge"][0]["id"]
    assert {item["source_id"] for item in first["evidence"]} == {
        "own-1",
        "own-2",
        "peer",
    }
    uncertain = empty_note()
    uncertain["memories"] = [claim(status="uncertain")]
    facts = analysis.build_draft(analysis.flatten_candidates([uncertain]), sources)[
        "facts"
    ]
    assert facts[0]["supported"] is False and facts[0]["status"] == "uncertain"
