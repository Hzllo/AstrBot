"""Validate model summaries without accepting invented source evidence."""

import json

import pytest

from astrbot.dashboard.services import virtual_person_analysis as analysis
from astrbot.dashboard.services.virtual_person_analysis import parse_analysis


@pytest.fixture
def summary():
    return {
        "persona_prompt": "Use concise replies.",
        "responsibilities": [],
        "capabilities": [],
        "work_topics": [],
        "facts": [
            {
                "text": "Prefers concise replies",
                "source_ids": ["own"],
                "supported": True,
            }
        ],
        "examples": [{"text": "Keep it brief.", "source_id": "own"}],
    }


@pytest.fixture
def sources():
    return {
        "own": {
            "source_id": "own",
            "text": "Keep it brief.",
            "owner_authored": True,
            "automation": False,
        }
    }


@pytest.mark.parametrize("language", ["json", "JSON", ""])
def test_complete_json_fence_keeps_evidence_and_verbatim_examples(
    summary, sources, language
):
    text = f" \n```{language}\r\n{json.dumps(summary)}\r\n```\n "
    result = parse_analysis(text, sources)
    assert result == summary


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_json_fence_preserves_unicode_inside_strings(summary, sources, separator):
    summary["persona_prompt"] = f"Concise{separator}replies."
    text = json.dumps(summary, ensure_ascii=False)
    assert parse_analysis(text, sources) == summary
    assert parse_analysis(f"```json\n{text}\n```", sources) == summary


@pytest.mark.parametrize(
    "wrap",
    [
        "Explanation:\n{}",
        "{}\nExplanation",
        "```python\n{}\n```",
        "```json\n{}",
        "{}\n{}",
        "```json\n{}\n```\n```json\n{}\n```",
    ],
)
def test_non_json_or_multiple_objects_are_rejected(summary, sources, wrap):
    text = json.dumps(summary)
    with pytest.raises(ValueError):
        parse_analysis(wrap.format(text, text), sources)


@pytest.mark.parametrize("text", [None, "", "[]", '{"persona_prompt":"truncated'])
def test_empty_or_truncated_output_is_a_validation_failure(sources, text):
    with pytest.raises(ValueError):
        parse_analysis(text, sources)


@pytest.mark.parametrize("field", ["facts", "examples", "responsibilities"])
def test_null_arrays_are_validation_failures(summary, sources, field):
    summary[field] = None
    with pytest.raises(ValueError):
        parse_analysis(json.dumps(summary), sources)


@pytest.mark.parametrize("prompt", ["", " \n\t"])
def test_blank_persona_is_rejected_before_it_can_be_checkpointed(
    summary, sources, prompt
):
    summary["persona_prompt"] = prompt
    with pytest.raises(ValueError):
        parse_analysis(json.dumps(summary), sources)


def test_fencing_does_not_allow_unknown_evidence_or_foreign_authorship(
    summary, sources
):
    summary["facts"][0]["source_ids"] = ["invented"]
    with pytest.raises(ValueError):
        parse_analysis(f"```json\n{json.dumps(summary)}\n```", sources)
    summary["facts"][0]["source_ids"] = ["own"]
    sources["own"]["owner_authored"] = False
    result = parse_analysis(f"```json\n{json.dumps(summary)}\n```", sources)
    assert result["facts"][0]["supported"] is False
    assert result["examples"] == []


def test_analysis_budget_and_serialized_batches_keep_every_source_character():
    materials = [
        {
            "source_id": f"source-{index}",
            "text": ('正文"\\\n' * 1400),
            "owner_authored": True,
        }
        for index in range(30)
    ]
    batches = analysis.analysis_batches(materials)
    assert analysis.ANALYSIS_CHARS == 64000
    assert all(
        len(json.dumps({"materials": batch}, ensure_ascii=False, separators=(",", ":")))
        <= 64000
        for batch in batches
    )
    assert max(len(part["text"]) for batch in batches for part in batch) <= 6000
    for material in materials:
        assert (
            "".join(
                part["text"]
                for batch in batches
                for part in batch
                if part["source_id"] == material["source_id"]
            )
            == material["text"]
        )


def test_declared_context_reduces_the_input_budget_without_an_invented_minimum():
    assert analysis.analysis_budget(0) == 64000
    assert analysis.analysis_budget(131072) == 64000
    assert 0 < analysis.analysis_budget(32768) < 32768 - 12000
    with pytest.raises(ValueError):
        analysis.analysis_budget(8192)


def test_trial_prefix_keeps_exact_old_boundaries_then_plans_the_remainder():
    material = {
        "source_id": "s" * 2048,
        "title": "t" * 512,
        "url": "https://example.invalid/",
        "text": "x" * 6000,
        "owner_authored": True,
        "automation": False,
    }
    material["url"] += "p" * (9000 - len(json.dumps(material, ensure_ascii=False)))
    assert len(json.dumps(material, ensure_ascii=False)) == 9000
    materials = [{**material, "text": material["text"] * 96}]
    parts = analysis.analysis_parts(materials)
    plan = analysis.analysis_plan(parts, 64000, completed_prefix=45)
    assert plan == [2] * 45 + [6]
    batches = analysis.analysis_batches(materials, plan=plan)
    assert [len(batch) for batch in batches] == plan
    assert [part for batch in batches for part in batch] == parts


@pytest.mark.parametrize("plan", [[0, 2], [-1, 3], [True, 1], [1], [3]])
def test_saved_analysis_plan_must_cover_the_source_parts_exactly(plan):
    with pytest.raises(ValueError):
        analysis.analysis_batches(
            [{"source_id": "source", "text": "x" * 12000}], plan=plan
        )


def test_too_small_analysis_budget_preserves_sources_and_reports_the_limit():
    materials = [{"source_id": "source", "text": "x" * 6000}]
    with pytest.raises(ValueError):
        analysis.analysis_batches(materials, budget=1000)
    assert materials[0]["text"] == "x" * 6000


def test_merge_groups_use_eight_way_fan_in_and_carry_a_single_tail(summary):
    notes = [{**summary, "persona_prompt": f"Summary {index}."} for index in range(9)]
    groups = analysis.merge_groups(notes)
    assert [len(group) for group in groups] == [8, 1]
    assert [note for group in groups for note in group] == notes


def test_merge_groups_respect_serialized_public_payload_size(summary):
    notes = [
        {
            **summary,
            "persona_prompt": "x" * 7000,
            "_source_ids": ["private-checkpoint" * 6000],
        }
        for _ in range(8)
    ]
    groups = analysis.merge_groups(notes)
    assert [len(group) for group in groups] == [4, 4]
    for group in groups:
        payload = {
            "analyses": [
                {key: value for key, value in note.items() if not key.startswith("_")}
                for note in group
            ]
        }
        assert (
            len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))) <= 30000
        )
    assert [note for group in groups for note in group] == notes


def test_unmergeable_summaries_fail_instead_of_carrying_forever(summary):
    notes = [{**summary, "persona_prompt": "x" * 16000} for _ in range(2)]
    with pytest.raises(ValueError):
        analysis.merge_groups(notes)


def test_merge_fits_two_valid_near_limit_notes_and_honors_a_smaller_context(summary):
    notes = [{**summary, "persona_prompt": "x" * 11500} for _ in range(2)]
    assert all(len(json.dumps(note)) <= 12000 for note in notes)
    assert analysis.merge_groups(notes) == [notes]
    with pytest.raises(ValueError):
        analysis.merge_groups(notes, budget=16000)
