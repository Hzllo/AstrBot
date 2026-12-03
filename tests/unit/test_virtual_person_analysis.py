"""Validate model summaries without accepting invented source evidence."""

import json

import pytest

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
