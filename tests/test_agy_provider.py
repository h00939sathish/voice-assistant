"""Tests for the optional Antigravity ACP provider."""

import os
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from assistant import agy_provider
from assistant.agy_provider import AgyProvider, _Collector, _format_prompt


class AgentMessageChunk:
    def __init__(self, text: str):
        self.content = SimpleNamespace(text=text)


class AgentThoughtChunk(AgentMessageChunk):
    pass


class UsageUpdate:
    def __init__(self, used: int, size: int):
        self.used = used
        self.size = size
        self.cost = None


def _enable(monkeypatch, *, binary="/usr/bin/agy", mode="complex"):
    monkeypatch.setattr(agy_provider, "AGY_ENABLED", True)
    monkeypatch.setattr(agy_provider, "AGY_MODE", mode)
    monkeypatch.setattr(agy_provider, "AGY_BIN", "agy")
    monkeypatch.setattr(agy_provider, "ACP_AVAILABLE", True)
    monkeypatch.setattr(agy_provider.shutil, "which", lambda _: binary)


def test_provider_disabled_by_default(monkeypatch):
    monkeypatch.setattr(agy_provider, "AGY_ENABLED", False)
    assert AgyProvider().available is False


def test_provider_requires_binary(monkeypatch):
    _enable(monkeypatch, binary=None)
    provider = AgyProvider()
    assert provider.available is False
    assert "not found" in provider.unavailable_reason


def test_provider_available_with_binary(monkeypatch):
    _enable(monkeypatch)
    assert AgyProvider().available is True


def test_provider_mode_off(monkeypatch):
    _enable(monkeypatch, mode="off")
    assert AgyProvider().available is False


def test_provider_requires_acp_package(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(agy_provider, "ACP_AVAILABLE", False)
    assert AgyProvider().available is False


@pytest.mark.asyncio
async def test_ask_returns_none_when_unavailable(monkeypatch):
    monkeypatch.setattr(agy_provider, "AGY_ENABLED", False)
    assert await AgyProvider().ask("hello") is None


@pytest.mark.asyncio
async def test_collector_keeps_spoken_chunks_and_drops_thoughts():
    collector = _Collector()
    await collector.session_update("s", AgentMessageChunk("Hello "))
    await collector.session_update("s", AgentThoughtChunk("secret reasoning"))
    await collector.session_update("s", AgentMessageChunk("there."))
    await collector.session_update("s", UsageUpdate(used=12, size=100))

    assert "".join(collector.chunks) == "Hello there."
    assert collector.last_usage == {"used": 12, "size": 100, "cost": None}


def test_format_prompt_includes_context_and_history():
    prompt = _format_prompt(
        "Why is the sky blue?",
        "The user prefers short answers.",
        [
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello."},
            {"role": "system", "content": "ignored"},
        ],
    )

    assert "Background facts about the user:" in prompt
    assert "The user prefers short answers." in prompt
    assert "User: Hi" in prompt
    assert "Assistant: Hello." in prompt
    assert "ignored" not in prompt
    assert prompt.endswith("User: Why is the sky blue?")


def test_format_prompt_without_extras_is_plain_user_text():
    assert _format_prompt("Hello", "", None) == "User: Hello"


def test_ensure_agent_definition_writes_persona(tmp_path, monkeypatch):
    monkeypatch.setattr(agy_provider, "AGY_AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(agy_provider, "AGY_AGENT", "buddy")
    monkeypatch.setattr(agy_provider, "AGY_INSTALL_AGENT", True)

    path = agy_provider.ensure_agent_definition()

    assert path is not None
    assert path == tmp_path / "buddy" / "agent.md"
    text = path.read_text(encoding="utf-8")
    assert "name: buddy" in text
    assert "tools: []" in text
    assert "commandExecutionPolicy: off" in text
    assert "Voice interface mode" in text
    assert "Never mention Antigravity" in text
