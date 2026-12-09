"""Fact extraction tests: JSON parsing and long-term storage without chat memory."""

import json

import pytest

from assistant.fact_extractor import FactExtractor
from assistant.long_term_memory import LongTermMemory


@pytest.mark.asyncio
async def test_extracted_facts_are_stored_without_conversation_memory(
    tmp_path, monkeypatch
):
    ltm = LongTermMemory(db_path=tmp_path / "memory.db")
    extractor = FactExtractor(llm_router=None, long_term_memory=ltm)

    async def fake_completion(prompt: str) -> str:
        return json.dumps(
            {
                "facts": [
                    {
                        "category": "preference",
                        "content": "User likes dark roast coffee",
                        "confidence": 0.95,
                    }
                ],
                "relationships": [],
            }
        )

    monkeypatch.setattr(extractor, "_get_fast_completion", fake_completion)

    await extractor.extract_facts_async(
        "I like dark roast coffee a lot.", "Noted; dark roast it is."
    )

    stored = [m.content for m in ltm.get_recent(limit=10)]
    assert "User likes dark roast coffee" in stored
