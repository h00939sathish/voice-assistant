import asyncio
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def load_api_server():
    path = Path(__file__).resolve().parents[1] / "assistant" / "api_server.py"
    spec = importlib.util.spec_from_file_location("api_server_contract", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_buddy_routes_are_registered():
    api_server = load_api_server()

    paths = {
        getattr(route, "path", "")
        for route in api_server.app.routes
        if getattr(route, "path", "").startswith("/buddy")
    }

    assert {
        "/buddy/status",
        "/buddy/state",
        "/buddy/usage",
        "/buddy/orb",
        "/buddy/routing",
        "/buddy/personality",
        "/buddy/chat",
        "/buddy/chat/stream",
        "/buddy/tool",
        "/buddy/tools",
        "/buddy/voice",
        "/buddy/voice-command",
        "/buddy/events",
        "/buddy/wake-word/start",
        "/buddy/wake-word/stop",
    }.issubset(paths)


def test_usage_summary_returns_starting_payload_before_assistant():
    api_server = load_api_server()
    usage = asyncio.run(api_server.usage_summary())
    assert usage["status"] == "starting"
    assert "llm" in usage
    assert "memory" in usage
    assert "personality" in usage


def test_status_reports_starting_before_assistant_injection():
    api_server = load_api_server()

    status = asyncio.run(api_server.status())

    assert status["status"] == "starting"
    assert status["assistant"] == "disconnected"


@pytest.mark.asyncio
async def test_chat_pipeline_uses_assistant_text_pipeline():
    api_server = load_api_server()

    class Assistant:
        async def process_text_chat(self, message, speak=False, source="api"):
            return f"{source}:{speak}:{message}"

    response = await api_server._run_chat_pipeline(
        Assistant(), "hello", speak=True, source="test"
    )

    assert response == "test:True:hello"


def test_tool_request_normalizes_aliases():
    api_server = load_api_server()

    req = api_server.BuddyToolRequest(tool="weather", command="weather in Pune")
    tool_name, args = api_server._normalize_tool_request(req)

    assert tool_name == "weather"
    assert args["command"] == "weather in Pune"


@pytest.mark.asyncio
async def test_desktop_windows_returns_live_window_list(monkeypatch):
    api_server = load_api_server()

    class FakeAgent:
        def list_windows(self):
            return [
                {"title": "Untitled - Notepad", "hwnd": 132, "process": "NOTEPAD.EXE"}
            ]

    fake_module = SimpleNamespace(DesktopAgent=FakeAgent, ScreenVision=None)
    monkeypatch.setitem(sys.modules, "assistant.desktop_agent", fake_module)
    monkeypatch.setattr(api_server, "_get_assistant", lambda: object())
    monkeypatch.setattr(api_server, "_remote_gate_response", lambda *a, **k: None)

    assert await api_server.desktop_windows() == {
        "windows": [
            {"title": "Untitled - Notepad", "hwnd": 132, "process": "NOTEPAD.EXE"}
        ]
    }


@pytest.mark.asyncio
async def test_desktop_screenshot_reports_capture_failure(monkeypatch):
    from fastapi import HTTPException

    class FakeVision:
        def save_screenshot(self, path):
            return False

    api_server = load_api_server()
    fake_module = SimpleNamespace(DesktopAgent=None, ScreenVision=FakeVision)
    monkeypatch.setitem(sys.modules, "assistant.desktop_agent", fake_module)
    monkeypatch.setattr(api_server, "_get_assistant", lambda: object())
    monkeypatch.setattr(api_server, "_remote_gate_response", lambda *a, **k: None)

    with pytest.raises(HTTPException) as exc:
        await api_server.desktop_screenshot()

    assert exc.value.status_code == 503


def test_desktop_agent_list_windows_uses_get_all_windows(monkeypatch):
    from assistant.desktop_agent import core

    fake_win = SimpleNamespace(
        title="Editor",
        visible=True,
        _hWnd=101,
        processID=None,
        isMinimized=False,
    )
    fake_gw = SimpleNamespace(getAllWindows=lambda: [fake_win])
    monkeypatch.setattr(core, "gw", fake_gw, raising=False)
    agent = core.DesktopAgent(log_actions=False)
    monkeypatch.setattr(agent._user32, "GetWindowThreadProcessId", lambda *a: 0)

    windows = agent.list_windows()
    assert len(windows) == 1
    assert windows[0]["title"] == "Editor"
    assert windows[0]["hwnd"] == 101
