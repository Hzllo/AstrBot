"""A completed no-evidence import must not offer an ineffective retry."""

import json

import pytest

from astrbot.core.provider.entities import LLMResponse
from astrbot.dashboard.services import virtual_person_analysis as analysis
from tests.unit.test_virtual_person_service import host as host
from tests.unit.test_virtual_person_service import settled


@pytest.mark.asyncio
async def test_no_persona_evidence_is_a_terminal_result_not_unfinished_work(host):
    async def no_evidence(**kwargs):
        return LLMResponse(
            role="assistant",
            completion_text=json.dumps(
                {kind: [] for kind in analysis.KINDS}
            ),
        )

    host.model.text_chat = no_evidence
    # Without owner-authored lines there is nothing to describe a persona from.
    for page in host.employee.pages["messages"]:
        page["items"] = [item for item in page["items"] if item["sender_id"] != "employee"]
    task = await host.service.start("fixture")
    ready = await settled(host.service, task["id"])
    assert isinstance(ready["can_retry"], bool)
    await host.service.use_collected(task["id"], "fixture")
    result = await settled(host.service, task["id"], ("partial", "completed", "failed"))
    assert result["status"] == "partial"
    assert result["outputs"]["persona"]["error"] == "NO_PERSONA_EVIDENCE"
    assert result["outputs"]["knowledge_base"]["status"] == "completed"
    assert result["outputs"]["memory"]["status"] == "completed"
    assert not result["can_retry"]
    knowledge_bases = await host.knowledge.list_kbs()
    assert len(knowledge_bases) == 1
    assert knowledge_bases[0].doc_count == 0
    assert knowledge_bases[0].chunk_count == 0
