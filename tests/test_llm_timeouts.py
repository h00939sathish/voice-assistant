"""LLM timeout configuration tests."""

import pytest

from assistant.llm_router import _timeout_from_env


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 12.0),
        ("", 12.0),
        ("45", 45.0),
        ("0.5", 0.5),
        (" 30 ", 30.0),
        ("0", 12.0),
        ("-5", 12.0),
        ("not-a-number", 12.0),
    ],
)
def test_timeout_from_env(monkeypatch, raw, expected):
    monkeypatch.delenv("BUDDY_TEST_TIMEOUT", raising=False)
    if raw is not None:
        monkeypatch.setenv("BUDDY_TEST_TIMEOUT", raw)

    assert _timeout_from_env("BUDDY_TEST_TIMEOUT", 12.0) == expected


def test_router_timeouts_are_positive():
    from assistant.llm_router import LLMRouter

    assert LLMRouter._CHAT_TIMEOUT > 0
    assert LLMRouter._TOOL_TIMEOUT > 0
    assert LLMRouter._TOOL_TIMEOUT >= LLMRouter._CHAT_TIMEOUT
