import re
import time

import pytest

import skills.memory_control_skill as memory_control_module
from assistant.long_term_memory import LongTermMemory


@pytest.fixture
def skill(tmp_path, monkeypatch):
    """Instantiate MemoryControlSkill backed by an isolated temporary database."""
    db_path = tmp_path / "memory.db"
    monkeypatch.setattr(
        memory_control_module,
        "LongTermMemory",
        lambda: LongTermMemory(db_path=db_path),
    )
    return memory_control_module.MemoryControlSkill()


@pytest.mark.asyncio
async def test_memory_control_store_search_delete_roundtrip(skill):
    marker = f"pytest-memory-marker-{int(time.time())}"

    save_resp = await skill.handle(f"remember that {marker}", {})
    save_match = re.search(r"memory #(\d+)", save_resp.lower())
    assert save_match, save_resp
    memory_id = int(save_match.group(1))

    search_resp = await skill.handle(f"search memory {marker}", {})
    assert marker in search_resp

    delete_req = await skill.handle(f"forget memory {memory_id}", {})
    token_match = re.search(
        rf"confirm delete memory {memory_id} (\d{{4}})", delete_req.lower()
    )
    assert token_match, delete_req
    token = token_match.group(1)

    confirm_resp = await skill.handle(f"confirm delete memory {memory_id} {token}", {})
    assert "deleted memory" in confirm_resp.lower()


@pytest.mark.asyncio
async def test_memory_control_correction_and_forget_query_flow(skill):
    marker_old = f"favorite color is red {int(time.time())}"
    marker_new = marker_old.replace("red", "blue")

    save_resp = await skill.handle(f"remember that {marker_old}", {})
    assert "saved memory" in save_resp.lower()

    correct_resp = await skill.handle(
        f"remember this instead {marker_new} instead of {marker_old}",
        {},
    )
    assert "updated memory" in correct_resp.lower()

    search_new = await skill.handle(f"search memory {marker_new}", {})
    assert marker_new in search_new

    forget_resp = await skill.handle(f"forget this {marker_new}", {})
    assert "forgot " in forget_resp.lower()

    search_after_forget = await skill.handle(f"search memory {marker_new}", {})
    assert "couldn't find" in search_after_forget.lower()


@pytest.mark.asyncio
async def test_memory_control_name_declaration_and_recall(skill):
    unknown_resp = await skill.handle("Do you know what is my name?", {})
    assert "don't know your name" in unknown_resp.lower()

    save_resp = await skill.handle(
        "My name is Sadish, please save it and keep telling yourself that my name is Sadish.",
        {},
    )
    assert "sadish" in save_resp.lower()

    recall_resp = await skill.handle("Do you know what is my name?", {})
    assert "your name is sadish" in recall_resp.lower()

    repeat_resp = await skill.handle("My name is Sadish", {})
    assert "already know" in repeat_resp.lower()
    assert "sadish" in repeat_resp.lower()
