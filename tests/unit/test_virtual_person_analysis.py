"""Compact transcripts, topic synthesis, relations and the fixed-form persona."""

import json

import pytest

from astrbot.dashboard.services import virtual_person_analysis as analysis


def source(
    identifier,
    text,
    *,
    owner=True,
    automation=False,
    context=None,
    created="2025-01-01T00:00:00+00:00",
    **fields,
):
    return {
        "source_id": identifier,
        "kind": "messages",
        "title": "Same display title",
        "text": text,
        "url": None,
        "created_at": created,
        "modified_at": None,
        "sender_id": "owner" if owner else "peer",
        "owner_authored": owner,
        "automation": automation,
        "context_id": context,
        "offset": 0,
        **fields,
    }


def group_message(identifier, text, *, owner=True, minute=0, **fields):
    return source(
        identifier,
        text,
        owner=owner,
        context="chat-a",
        created=f"2025-01-01T00:{minute:02d}:00+00:00",
        chat_type="group",
        chat_name="Fixture ops group",
        sender_name=None if owner else "Peer Name",
        **fields,
    )


def output(**arrays):
    return json.dumps({kind: arrays.get(kind, []) for kind in analysis.KINDS})


@pytest.fixture
def window():
    return [
        group_message("messages:m1", "Can the shipment arrive early?", owner=False),
        group_message(
            "messages:m2",
            "Yes, I will confirm with the fleet.",
            minute=1,
            parent_id="m1",
        ),
        group_message(
            "messages:m3", "Reminder", owner=False, automation=True, minute=2
        ),
    ]


def test_normalization_keeps_message_conversation_fields_only_for_messages():
    item = {
        "kind": "messages",
        "source_id": "messages:one",
        "text": "Body",
        "sender_id": "owner",
        "owner_authored": True,
        "chat_type": "group",
        "chat_name": " Ops ",
        "sender_name": "Owner",
        "thread_id": "omt_1",
        "parent_id": "om_0",
        "peer_id": "",
    }
    normalized = analysis.normalize_material(item, "messages", "owner")
    assert normalized["chat_name"] == "Ops" and normalized["peer_id"] is None
    assert normalized["owner_authored"] is True
    document = analysis.normalize_material(
        {**item, "kind": "documents"}, "documents", "owner"
    )
    assert "chat_name" not in document


def test_parts_sort_conversations_and_threads_by_time():
    later = source("later", "Later", context="chat-a")
    earlier = source(
        "earlier", "Earlier", context="chat-a", created="2024-12-31T23:00:00+00:00"
    )
    threaded = source("thread", "Thread", context="chat-a", thread_id="t1")
    other = source("other", "Other", context="chat-b")
    parts = analysis.analysis_parts([later, other, threaded, earlier])
    order = [part["source_id"] for part in parts]
    assert order.index("earlier") + 1 == order.index("later")
    assert (
        order.index("thread")
        not in {
            order.index("earlier") + 1,
            order.index("later") - 1,
        }
        or order[-1] == "thread"
    )


def test_transcript_names_the_conversation_once_and_numbers_lines(window):
    text, labels = analysis.render_window(analysis.analysis_parts(window))
    lines = text.splitlines()
    assert lines[0] == "=== 会话 c1 | 群聊「Fixture ops group」 ==="
    assert text.count("Fixture ops group") == 1
    assert lines[1].startswith("#1 [") and lines[1].endswith(
        "Peer Name: Can the shipment arrive early?"
    )
    assert "我: Yes, I will confirm with the fleet. (回复 #1)" in lines[2]
    assert "(自动)" in lines[3]
    for hidden in ("messages:m1", "chat-a", "owner", "Same display title"):
        assert hidden not in text
    assert set(labels) == {"c1"}


def test_documents_and_meetings_get_their_own_headers():
    document = {
        **source("documents:d1", "Manual body"),
        "kind": "documents",
        "title": "Pricing manual",
        "modified_at": "2025-02-01T00:00:00+00:00",
    }
    meeting = {**source("meetings:x", "Notes"), "kind": "meetings", "title": "Weekly"}
    text, labels = analysis.render_window(analysis.analysis_parts([document, meeting]))
    assert "=== 文档 c1「Pricing manual」 | 2025-02-0" in text
    assert "=== 纪要 c2「Weekly」" in text
    assert "#1\nManual body" in text and len(labels) == 2


def test_batches_stay_within_the_window_and_carry_bounded_context():
    materials = [
        source(
            f"messages:{index}",
            "正文" * 1400,
            context="chat-a",
            created=f"2025-01-01T00:{index:02d}:00+00:00",
        )
        for index in range(20)
    ]
    batches = analysis.analysis_batches(materials)
    assert all(
        len(analysis.render_window(batch)[0]) <= analysis.ANALYSIS_CHARS
        for batch in batches
    )
    for material in materials:
        fresh = {
            part["offset"]: part["text"]
            for batch in batches
            for part in batch
            if part["source_id"] == material["source_id"]
            and not part.get("context_only")
        }
        assert "".join(fresh[key] for key in sorted(fresh)) == material["text"]
    assert any(part.get("context_only") for batch in batches[1:] for part in batch)
    assert "(上文)" in analysis.render_window(batches[1])[0]


def test_compact_transcript_fits_far_more_messages_than_json():
    materials = [
        group_message(f"messages:{index}", "好的，我确认下", minute=index % 60)
        for index in range(600)
    ]
    windows = len(analysis.analysis_plan(analysis.analysis_parts(materials)))
    as_json = (
        sum(len(json.dumps(item, ensure_ascii=False)) for item in materials)
        / analysis.ANALYSIS_CHARS
    )
    assert windows * 4 <= as_json


def test_budget_and_saved_plans_are_validated():
    assert analysis.analysis_budget(0) == analysis.ANALYSIS_CHARS
    assert analysis.analysis_budget(131072) == analysis.ANALYSIS_CHARS
    with pytest.raises(ValueError):
        analysis.analysis_budget(8192)
    for counts in ([0, 2], [-1, 3], [True, 1], [1], [3]):
        with pytest.raises(ValueError):
            analysis.analysis_batches([source("one", "x" * 12000)], plan=counts)


@pytest.mark.parametrize("fence", [None, "json", ""])
def test_extraction_maps_reference_numbers_to_source_ids(window, fence):
    batch = analysis.analysis_parts(window)
    body = output(
        knowledge=[
            {
                "topic": "Early delivery",
                "text": "Confirm early delivery with the fleet.",
                "refs": [1, 2],
                "as_of": None,
                "status": "current",
            }
        ],
        memories=[
            {
                "text": "I coordinate the fleet.",
                "refs": [2],
                "as_of": None,
                "status": "current",
            }
        ],
    )
    if fence is not None:
        body = f"```{fence}\n{body}\n```"
    note = analysis.parse_analysis(body, batch)
    assert note["knowledge"][0]["source_ids"] == ["messages:m1", "messages:m2"]
    assert note["memories"][0]["source_ids"] == ["messages:m2"]


VALID_KNOWLEDGE = {
    "topic": "Fleet",
    "text": "Confirm early delivery with the fleet.",
    "refs": [2],
    "as_of": None,
    "status": "current",
}


def test_an_output_whose_every_item_is_dropped_is_rejected_whole(window):
    parts = analysis.analysis_parts(window)
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_analysis(
            output(knowledge=[{**VALID_KNOWLEDGE, "refs": ["#2"]}]), parts
        )
    assert analysis.parse_analysis(output(), parts)["knowledge"] == []


@pytest.mark.parametrize(
    "arrays",
    [
        {"memories": [{"text": "x", "refs": [1], "as_of": None, "status": "current"}]},
        {"profile": [{"text": "x", "refs": [3], "as_of": None, "status": "current"}]},
        {"knowledge": [{**VALID_KNOWLEDGE, "refs": [9]}]},
        {"knowledge": [{**VALID_KNOWLEDGE, "refs": ["1"]}]},
        {"knowledge": [{**VALID_KNOWLEDGE, "refs": []}]},
    ],
)
def test_foreign_automated_or_unknown_evidence_drops_only_that_item(window, arrays):
    arrays = {**arrays, "knowledge": [*arrays.get("knowledge", []), VALID_KNOWLEDGE]}
    note = analysis.parse_analysis(output(**arrays), analysis.analysis_parts(window))
    assert note["_dropped"] == 1
    assert [item["source_ids"] for item in note["knowledge"]] == [["messages:m2"]]
    assert note["profile"] == note["memories"] == []


@pytest.mark.parametrize(
    "item",
    [
        {**VALID_KNOWLEDGE, "as_of": "2025-02-30"},
        {**VALID_KNOWLEDGE, "status": "final"},
        {key: value for key, value in VALID_KNOWLEDGE.items() if key != "refs"},
    ],
)
def test_structurally_invalid_items_still_reject_the_output(window, item):
    with pytest.raises(analysis.AnalysisValidationError) as error:
        analysis.parse_analysis(
            output(knowledge=[item, VALID_KNOWLEDGE]), analysis.analysis_parts(window)
        )
    assert str(error.value) == "invalid_structure"


@pytest.mark.parametrize(
    "value", ["", "[]", "{}", json.dumps({"knowledge": None}), "x" * 12001]
)
def test_invalid_shapes_are_rejected(window, value):
    with pytest.raises(analysis.AnalysisValidationError):
        analysis.parse_analysis(value, analysis.analysis_parts(window))


def busy_chat(owner_lines, *, chat_type="group", context="chat-a", peer=None):
    lines = []
    for index in range(owner_lines):
        lines.append(
            source(
                f"messages:{context}:{index}",
                f"Owner line {index}",
                context=context,
                chat_type=chat_type,
                chat_name="Busy group" if chat_type == "group" else None,
                peer_id=peer,
                created=f"2025-01-0{1 + index // 60}T00:{index % 60:02d}:00+00:00",
            )
        )
    lines.append(
        source(
            f"messages:{context}:peer",
            "Peer line",
            owner=False,
            context=context,
            chat_type=chat_type,
            chat_name="Busy group" if chat_type == "group" else None,
            peer_id=peer,
            sender_name="Colleague",
            created="2025-01-03T00:00:00+00:00",
        )
    )
    if peer:
        lines[-1]["sender_id"] = peer
    return lines


def test_relations_need_ten_owner_lines_and_keep_ranked_limits(monkeypatch):
    subjects = analysis.relation_subjects(
        busy_chat(10)
        + busy_chat(9, context="chat-quiet")
        + busy_chat(12, chat_type="p2p", context="chat-p", peer="ou_peer")
    )
    assert subjects["group:chat-a"]["name"] == "Busy group"
    assert subjects["person:ou_peer"]["name"] == "Colleague"
    assert subjects["person:ou_peer"]["last_seen"] == "2025-01-03T00:00:00+00:00"
    assert "group:chat-quiet" not in subjects
    monkeypatch.setitem(analysis.RELATION_LIMITS, "group", 1)
    ranked = analysis.relation_subjects(busy_chat(10) + busy_chat(11, context="chat-b"))
    assert [key for key in ranked if key.startswith("group:")] == ["group:chat-b"]


def test_relation_notes_are_kept_only_for_marked_conversations():
    batch = analysis.analysis_parts(busy_chat(10) + busy_chat(3, context="chat-z"))
    text, labels = analysis.render_window(batch)
    marked = [label for label, part in labels.items() if part.get("_relation")]
    assert len(marked) == 1 and "| 关系 ===" in text
    unmarked = next(label for label in labels if label not in marked)

    def refs(label):
        return [
            number
            for number, part in enumerate(batch, 1)
            if part["context_id"] == labels[label]["context_id"]
        ][:2]

    relation = {"role": "Ops team", "topics": "Pickups", "tone": "Short"}
    note = analysis.parse_analysis(
        output(
            relations=[
                {"conversation": marked[0], **relation, "refs": refs(marked[0])},
                {"conversation": unmarked, **relation, "refs": refs(unmarked)},
            ]
        ),
        batch,
    )
    assert [item["subject"] for item in note["relations"]] == ["group:chat-a"]
    assert "_dropped" not in note
    mismatched = analysis.parse_analysis(
        output(
            relations=[
                {"conversation": marked[0], **relation, "refs": refs(unmarked)},
                {"conversation": "c99", **relation, "refs": refs(marked[0])},
                {"conversation": marked[0], **relation, "refs": refs(marked[0])},
            ]
        ),
        batch,
    )
    assert mismatched["_dropped"] == 2
    assert [item["subject"] for item in mismatched["relations"]] == ["group:chat-a"]


def atom(identifier, topic, text, *, as_of=None, status="current"):
    return {
        "id": identifier,
        "topic": topic,
        "text": text,
        "as_of": as_of,
        "status": status,
        "source_ids": [f"messages:{identifier}"],
    }


def test_knowledge_is_clustered_globally_and_split_by_budget():
    atoms = [
        atom("a", "Pricing", "Quote rule"),
        atom("b", "pricing rules", "Discount rule"),
        atom("c", "Warehouse", "Pickup rule"),
    ]
    vectors = [[1.0, 0.0], [0.95, 0.05], [0.0, 1.0]]
    clusters = analysis.cluster_atoms(atoms, vectors)
    assert [[item["id"] for item in cluster] for cluster in clusters] == [
        ["a", "b"],
        ["c"],
    ]
    many = [atom(str(index), "Pricing", "x" * 500) for index in range(80)]
    split = analysis.cluster_atoms(many, [[1.0, 0.0]] * 80)
    assert len(split) > 1 and sum(map(len, split)) == 80
    assert all(
        len(analysis.topic_payload(item)) <= analysis.TOPIC_CHARS for item in split
    )
    fallback = analysis.cluster_atoms(atoms, None)
    assert len(fallback) == 3
    with pytest.raises(ValueError):
        analysis.cluster_atoms(atoms, [[0.0, 0.0]] * 3)


def test_knowledge_atoms_union_provenance_of_exact_duplicates():
    note = {
        "knowledge": [atom("x", "Pricing", "Quote rule")],
        "profile": [],
        "memories": [],
        "relations": [],
    }
    other = json.loads(json.dumps(note))
    other["knowledge"][0]["source_ids"] = ["messages:other"]
    [merged] = analysis.knowledge_atoms([note, other])
    assert merged["source_ids"] == ["messages:other", "messages:x"]


def topic_output(points, title="Pricing", scope=""):
    return json.dumps({"title": title, "scope": scope, "points": points})


def test_topic_document_covers_inputs_and_keeps_history_and_conflicts():
    cluster = [
        atom("a", "Pricing", "Quote in USD", as_of="2025-03-01"),
        atom(
            "b",
            "Pricing",
            "Quoted in CNY before",
            as_of="2024-01-01",
            status="historical",
        ),
        atom("c", "Pricing", "Maybe quote in EUR", status="uncertain"),
    ]
    topic = analysis.parse_topic(
        topic_output(
            [
                {
                    "text": "Quote in USD",
                    "input_ids": ["p1"],
                    "as_of": "2025-03-01",
                    "status": "current",
                },
                {
                    "text": "CNY before",
                    "input_ids": ["p2"],
                    "as_of": "2024-01-01",
                    "status": "historical",
                },
                {
                    "text": "EUR unresolved",
                    "input_ids": ["p3"],
                    "as_of": None,
                    "status": "uncertain",
                },
            ]
        ),
        cluster,
    )
    assert [point["source_ids"] for point in topic["points"]] == [
        ["messages:a"],
        ["messages:b"],
        ["messages:c"],
    ]
    invalid = [
        [
            {
                "text": "Quote",
                "input_ids": ["p1"],
                "as_of": "2025-03-01",
                "status": "current",
            }
        ],
        [
            {
                "text": "All",
                "input_ids": ["p1", "p2", "p3"],
                "as_of": None,
                "status": "current",
            },
        ],
        [
            {
                "text": "Quote",
                "input_ids": ["p1", "p2", "p3"],
                "as_of": "2026-01-01",
                "status": "uncertain",
            },
        ],
        [{"text": "x", "input_ids": ["p9"], "as_of": None, "status": "uncertain"}],
    ]
    for points in invalid:
        with pytest.raises(analysis.AnalysisValidationError):
            analysis.parse_topic(topic_output(points), cluster)


def test_topic_drops_only_points_with_invalid_evidence():
    cluster = [
        atom("a", "Pricing", "Quote in USD", as_of="2025-03-01"),
        atom("b", "Pricing", "Maybe quote in EUR", status="uncertain"),
    ]
    good = {
        "text": "Quote in USD",
        "input_ids": ["p1"],
        "as_of": "2025-03-01",
        "status": "current",
    }
    # Promotes an uncertain input; its input keeps the validated wording instead.
    promoted = {"text": "EUR", "input_ids": ["p2"], "as_of": None, "status": "current"}
    unknown = {**good, "input_ids": ["p1", "p9"]}
    topic = analysis.parse_topic(topic_output([good, promoted, unknown]), cluster)
    assert topic["_dropped"] == 2
    assert [(point["text"], point["status"]) for point in topic["points"]] == [
        ("Quote in USD", "current"),
        ("Maybe quote in EUR", "uncertain"),
    ]
    assert topic["points"][1]["source_ids"] == ["messages:b"]
    with pytest.raises(analysis.AnalysisValidationError) as error:
        analysis.parse_topic(topic_output([promoted, {**good, "status": "x"}]), cluster)
    assert str(error.value) == "invalid_structure"
    with pytest.raises(analysis.AnalysisValidationError) as error:
        analysis.parse_topic(
            topic_output([promoted, {**good, "input_ids": ["p9"]}]), cluster
        )
    assert str(error.value) == "incomplete_coverage"
    with pytest.raises(analysis.AnalysisValidationError) as error:
        analysis.parse_topic(
            topic_output([promoted, {**good, "text": "USD until 2026-01-01"}, unknown]),
            cluster,
        )
    assert str(error.value) == "invalid_evidence"


def test_categories_cover_every_topic_in_at_most_twelve():
    assert analysis.parse_categories(
        json.dumps(
            {
                "categories": [
                    {"name": "Sales", "topics": [2, 1]},
                    {"name": "Ops", "topics": [3]},
                ]
            }
        ),
        3,
    ) == ["Sales", "Sales", "Ops"]
    too_many = {"categories": [{"name": str(i), "topics": [i]} for i in range(1, 14)]}
    for value, count in (
        (too_many, 13),
        ({"categories": [{"name": "A", "topics": [1]}]}, 2),
        ({"categories": [{"name": "A", "topics": [1, 1]}]}, 1),
        (
            {
                "categories": [
                    {"name": "A", "topics": [1]},
                    {"name": "B", "topics": [1]},
                ]
            },
            1,
        ),
    ):
        with pytest.raises(analysis.AnalysisValidationError):
            analysis.parse_categories(json.dumps(value), count)


def owner_messages():
    texts = [
        "好的",
        "收到哈",
        "我确认下再回你",
        "OK 我看看这个 case 吧",
        "明天上午到仓库！",
    ]
    items = []
    for index in range(30):
        items.append(
            source(
                f"messages:o{index}",
                texts[index % len(texts)],
                context=f"chat-{index % 3}",
                chat_type="p2p" if index % 3 else "group",
                # Each conversation gets one owner line per minute: consecutive bursts.
                created=f"2025-01-01T00:{index // 3:02d}:00+00:00",
            )
        )
    items.append(
        source(
            "messages:peer",
            "Peer words",
            owner=False,
            chat_type="p2p",
            context="chat-1",
        )
    )
    items.append(
        source(
            "messages:bot",
            "Auto words",
            automation=True,
            chat_type="p2p",
            context="chat-1",
        )
    )
    return items


def test_speech_statistics_are_numbers_by_chat_type():
    stats = analysis.speech_stats(owner_messages())
    assert set(stats) == {"p2p", "group"}
    assert stats["p2p"]["messages"] + stats["group"]["messages"] == 30
    assert 0 < stats["group"]["particle_share"] <= 1
    assert sum(stats["p2p"]["length_share"].values()) == pytest.approx(1, abs=0.01)
    assert stats["group"]["burst_share"] > 0


def test_persona_samples_are_owner_lines_spread_across_strata(monkeypatch):
    samples = analysis.persona_samples(owner_messages())
    assert {sample["source_id"] for sample in samples} <= {
        f"messages:o{index}" for index in range(30)
    }
    assert {sample["chat"] for sample in samples} == {"私聊", "群聊"}
    monkeypatch.setattr(analysis, "PERSONA_SAMPLES", 4)
    assert len(analysis.persona_samples(owner_messages())) == 4


def persona_output(**changes):
    value = {
        "who": "Fixture Owner, warehouse coordinator",
        "personality": ["Direct", "Calm", "Careful"],
        "reply": {
            "length": "One or two short sentences.",
            "tone": "Plain, with 哈 sometimes.",
            "address": "Names peers directly.",
            "group_private": "Shorter in groups.",
            "uncertain": "Says 我确认下再回你.",
        },
        "examples": [{"situation": "When unsure", "sample": "s1", "quote": "我确认下"}],
    }
    value.update(changes)
    return json.dumps(value, ensure_ascii=False)


def test_persona_renders_five_fixed_sections_with_verbatim_examples():
    samples = [
        {
            "id": "s1",
            "source_id": "messages:o2",
            "chat": "私聊",
            "text": "我确认下再回你",
        }
    ]
    persona = analysis.parse_persona(persona_output(), samples, "zh-CN")
    headings = [
        line for line in persona["prompt"].splitlines() if line.startswith("## ")
    ]
    assert headings == ["## 我是谁", "## 性格", "## 回复方式", "## 示范", "## 固定规则"]
    assert "根据知识库" in persona["prompt"]
    assert persona["examples"] == [
        {"situation": "When unsure", "source_id": "messages:o2", "text": "我确认下"}
    ]
    assert len(persona["prompt"]) <= analysis.PERSONA_CHARS
    english = analysis.parse_persona(persona_output(), samples, "en-US")
    assert "## Who I am" in english["prompt"]
    assert '- When unsure: "我确认下"' in english["prompt"]


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"personality": ["Only one"]}, "invalid_structure"),
        ({"who": "x" * 61}, "invalid_structure"),
        ({"examples": "not a list"}, "invalid_structure"),
        (
            {
                "personality": ["x" * 200] * 5,
                "reply": {
                    key: "y" * 400
                    for key in (
                        "length",
                        "tone",
                        "address",
                        "group_private",
                        "uncertain",
                    )
                },
            },
            "persona_too_long",
        ),
    ],
)
def test_persona_rejects_invalid_or_overlong_output_without_truncating(changes, reason):
    samples = [
        {
            "id": "s1",
            "source_id": "messages:o2",
            "chat": "私聊",
            "text": "我确认下再回你",
        }
    ]
    with pytest.raises(analysis.AnalysisValidationError) as error:
        analysis.parse_persona(persona_output(**changes), samples, "zh-CN")
    assert str(error.value) == reason


def test_profile_observations_merge_meaning_and_rank_by_count():
    note = {
        "profile": [
            {
                "text": "Coordinates the warehouse",
                "source_ids": ["messages:a"],
                "as_of": None,
                "status": "current",
            },
            {
                "text": "Runs the warehouse",
                "source_ids": ["messages:b"],
                "as_of": None,
                "status": "current",
            },
            {
                "text": "Maybe a manager",
                "source_ids": ["messages:c"],
                "as_of": None,
                "status": "uncertain",
            },
        ]
    }
    candidates = analysis.profile_candidates([note, note])
    assert [item["count"] for item in candidates] == [2, 2]
    merged = analysis.profile_observations(candidates, [[1.0, 0.0], [0.99, 0.01]])
    assert len(merged) == 1 and merged[0]["count"] == 4
    assert merged[0]["source_ids"] == ["messages:a", "messages:b"]


def test_memory_and_relation_facts_are_clean_sentences():
    note = {
        "memories": [
            {
                "text": "I prefer morning pickups.",
                "source_ids": ["messages:a"],
                "as_of": "2025-01-02",
                "status": "current",
            },
            {
                "text": "Maybe moving teams.",
                "source_ids": ["messages:b"],
                "as_of": None,
                "status": "uncertain",
            },
        ]
    }
    facts = analysis.memory_facts([note, note], "zh-CN")
    assert {fact["text"] for fact in facts} == {
        "[2025-01-02] I prefer morning pickups.",
        "[待确认信息] Maybe moving teams.",
    }
    assert {fact["supported"] for fact in facts} == {True, False}
    relation = analysis.relation_fact(
        "person:ou_peer",
        {"name": "Colleague", "last_seen": "2025-03-05T08:00:00+00:00"},
        {"role": "华东仓运营", "topics": "提货时间", "tone": "直接、简短"},
        ["messages:a"],
        "zh-CN",
    )
    assert (
        relation["text"]
        == "Colleague：华东仓运营。常和我聊：提货时间。我和对方沟通时：直接、简短。最近一次交流：2025-03-05。"
    )
    for text in [relation["text"], *[fact["text"] for fact in facts]]:
        assert "{" not in text and "source" not in text


def test_topic_markdown_repeats_category_and_title_on_the_first_line():
    topic = {
        "category": "客户与报价",
        "title": "报价规则",
        "scope": "华东客户",
        "sections": [
            {
                "text": "按美元报价",
                "source_ids": ["messages:a"],
                "as_of": "2025-03-01",
                "status": "current",
            },
            {
                "text": "以前按人民币",
                "source_ids": ["messages:b"],
                "as_of": None,
                "status": "historical",
            },
        ],
    }
    markdown = analysis.topic_markdown(topic, "zh-CN")
    assert markdown.splitlines()[0] == "客户与报价｜报价规则"
    assert "## 现行要点\n\n- [2025-03-01] 按美元报价" in markdown
    assert "## 历史变化" in markdown and "## 未定与冲突" not in markdown
    assert markdown.endswith("来源数：2") and "messages:a" not in markdown


def test_draft_keeps_independent_resources_and_only_referenced_evidence():
    materials = [source("messages:a", "Body A"), source("messages:unused", "Unused")]
    draft = analysis.build_draft(
        topics=[
            {
                "title": "Pricing",
                "category": "Sales",
                "scope": "",
                "points": [
                    {
                        "text": "Rule",
                        "source_ids": ["messages:a"],
                        "as_of": None,
                        "status": "current",
                    }
                ],
            }
        ],
        facts=[],
        persona={"prompt": "", "error": "NO_PERSONA_EVIDENCE"},
        observations=[],
        materials=materials,
    )
    assert draft["persona_error"] == "NO_PERSONA_EVIDENCE"
    assert draft["categories"] == ["Sales"] and draft["work_topics"] == ["Pricing"]
    assert draft["knowledge"][0]["sections"][0]["heading"] == "现行要点"
    assert [entry["source_id"] for entry in draft["evidence"]] == ["messages:a"]
    assert len(draft["revision"]) == 64


def test_collection_stats_count_coverage_without_source_content():
    materials = [
        group_message("messages:1", "secret body one"),
        source(
            "messages:2",
            "secret body two",
            context="chat-p",
            chat_type="p2p",
            peer_id="ou_peer",
        ),
    ]
    stats = analysis.collection_stats(materials)
    assert stats["sources"]["messages"] == 2 and stats["chat"]["group_ratio"] == 0.5
    assert stats["coverage"]["peer_id_in_p2p"] == 1.0
    assert stats["extraction_windows"] == 1
    serialized = json.dumps(stats)
    for hidden in ("secret", "Fixture ops group", "ou_peer", "messages:1"):
        assert hidden not in serialized
    assert analysis.collection_stats([])["extraction_windows"] == 0


def test_topics_with_the_same_category_and_title_become_one_document():
    point = {"source_ids": ["messages:a"], "as_of": None, "status": "current"}
    topics = [
        {
            "title": "Pricing",
            "category": "Sales",
            "scope": "",
            "points": [{**point, "text": "One"}],
        },
        {
            "title": "Pricing",
            "category": "Sales",
            "scope": "East",
            "points": [{**point, "text": "Two"}],
        },
        {
            "title": "Pricing",
            "category": "Ops",
            "scope": "",
            "points": [{**point, "text": "Three"}],
        },
    ]
    draft = analysis.build_draft(
        topics=topics,
        facts=[],
        persona={"prompt": "", "error": None},
        observations=[],
        materials=[source("messages:a", "Body")],
    )
    assert len(draft["knowledge"]) == 2
    assert len({topic["id"] for topic in draft["knowledge"]}) == 2
    [sales] = [topic for topic in draft["knowledge"] if topic["category"] == "Sales"]
    assert [section["text"] for section in sales["sections"]] == ["One", "Two"]
    assert sales["scope"] == "East"


def test_relation_memory_identity_follows_its_content():
    meta = {"name": "Colleague", "last_seen": "2025-03-05T08:00:00+00:00"}
    first = analysis.relation_fact(
        "person:ou_peer", meta, {"role": "Ops", "topics": "", "tone": ""}, [], "zh-CN"
    )
    second = analysis.relation_fact(
        "person:ou_peer", meta, {"role": "Sales", "topics": "", "tone": ""}, [], "zh-CN"
    )
    assert first["id"] != second["id"]


def test_persona_drops_an_unmatched_example_and_keeps_a_verbatim_one():
    samples = [
        {
            "id": "s1",
            "source_id": "messages:o2",
            "chat": "私聊",
            "text": "我确认下再回你",
        }
    ]
    invented = [{"situation": "s", "sample": "s1", "quote": "invented"}]
    persona = analysis.parse_persona(
        persona_output(examples=invented), samples, "zh-CN"
    )
    headings = [
        line for line in persona["prompt"].splitlines() if line.startswith("## ")
    ]
    assert headings == ["## 我是谁", "## 性格", "## 回复方式", "## 示范", "## 固定规则"]
    assert persona["examples"] == [
        {"situation": "示例", "source_id": "messages:o2", "text": "我确认下再回你"}
    ]
    english = analysis.parse_persona(
        persona_output(examples=invented), samples, "en-US"
    )
    assert english["examples"][0]["situation"] == "Example"
    mixed = [*invented, {"situation": "Unsure", "sample": "s1", "quote": "我确认下"}]
    kept = analysis.parse_persona(persona_output(examples=mixed), samples, "zh-CN")
    assert [item["text"] for item in kept["examples"]] == ["我确认下"]


def test_context_lines_alone_are_not_evidence():
    materials = [
        source(
            f"messages:{index}",
            "正文" * 2900,
            context="chat-a",
            created=f"2025-01-01T00:{index:02d}:00+00:00",
        )
        for index in range(8)
    ]
    batch = next(
        batch
        for batch in analysis.analysis_batches(materials)
        if any(part.get("context_only") for part in batch)
    )
    context = next(n for n, part in enumerate(batch, 1) if part.get("context_only"))
    fresh = next(n for n, part in enumerate(batch, 1) if not part.get("context_only"))
    item = {"topic": "t", "text": "x", "as_of": None, "status": "current"}
    with pytest.raises(analysis.AnalysisValidationError, match="invalid_evidence"):
        analysis.parse_analysis(output(knowledge=[{**item, "refs": [context]}]), batch)
    note = analysis.parse_analysis(
        output(knowledge=[{**item, "refs": [context, fresh]}]), batch
    )
    assert len(note["knowledge"]) == 1


def test_split_window_keeps_leading_context_in_both_halves():
    context = [{"source_id": "c", "context_only": True}]
    fresh = [{"source_id": str(number)} for number in range(5)]
    first, second = analysis.split_window(context + fresh)
    assert first == context + fresh[:2] and second == context + fresh[2:]
    assert analysis.split_window(context + fresh[:1]) is None
