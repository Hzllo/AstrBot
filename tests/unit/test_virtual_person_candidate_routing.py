"""Semantic routing groups references without deciding their factual content."""

import json

import pytest

from astrbot.dashboard.services.virtual_person_analysis import consolidation_payload
from astrbot.dashboard.services.virtual_person_service import _candidate_groups


def candidate(identifier, kind="knowledge", scope="Project A", subtype="identity"):
    value = {"title": identifier, "scope": scope, "sections": []}
    if kind == "profile":
        value = {
            "kind": subtype,
            "text": identifier,
            "source_ids": [identifier],
            "as_of": None,
            "status": "current",
        }
    return {"id": identifier, "kind": kind, "value": value}


def memberships(groups):
    return sorted(sorted(item["id"] for item in group) for group in groups)


def test_similar_topics_share_a_group_but_different_scopes_and_kinds_do_not():
    values = [
        candidate("procedure"),
        candidate("execution steps"),
        candidate("unrelated"),
        candidate("other project", scope="Project B"),
        candidate("owner", kind="profile"),
        candidate("skill", kind="profile", subtype="capability"),
    ]
    vectors = [[1, 0], [0.99, 0.01], [0, 1], [1, 0], [1, 0], [1, 0]]
    groups = _candidate_groups(values, vectors, 30000)
    assert memberships(groups) == [
        ["execution steps", "procedure"],
        ["other project"],
        ["owner"],
        ["skill"],
        ["unrelated"],
    ]
    assert memberships(
        _candidate_groups(list(reversed(values)), list(reversed(vectors)), 30000)
    ) == memberships(groups)


def test_grouping_bounds_payload_and_live_model_work_without_dropping_items():
    values = [candidate(f"topic-{index:03}") for index in range(35)]
    groups = _candidate_groups(values, [[1.0, 0.0]] * len(values), 700)
    assert {item["id"] for group in groups for item in group} == {
        item["id"] for item in values
    }
    assert sum(map(len, groups)) == len(values)
    assert all(len(group) <= 8 for group in groups)
    assert all(
        len(
            json.dumps(
                consolidation_payload(group), ensure_ascii=False, separators=(",", ":")
            )
        )
        <= 700
        for group in groups
    )


@pytest.mark.parametrize("vectors", [[[0, 0]], [[float("nan"), 1]], [[1, 0], [1, 0]]])
def test_invalid_embedding_results_are_rejected(vectors):
    with pytest.raises(ValueError):
        _candidate_groups([candidate("topic")], vectors, 30000)


def test_missing_routing_embeddings_still_preserve_every_valid_candidate():
    values = [candidate("one"), candidate("two"), candidate("other", scope="Project B")]
    assert memberships(_candidate_groups(values, None, 30000)) == [
        ["one", "two"],
        ["other"],
    ]
    assert _candidate_groups([], [], 30000) == []
