from unittest.mock import AsyncMock

import pytest

from assistant.skill_router import SkillRouter
from assistant.skills_registry import SkillsRegistry


@pytest.fixture
def loaded_router():
    router = SkillRouter()
    router.load_skills()
    return router


def test_match_skill_prefers_specific_keyword_over_generic_match(loaded_router):
    matched = SkillsRegistry.match_skill("what is my cpu usage")
    assert matched is not None
    assert matched.name == "system_monitor"


@pytest.mark.asyncio
async def test_registry_queries_route_directly(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    result = await loaded_router.route("what time is it", {})

    assert result == "ok"


@pytest.mark.asyncio
async def test_reminder_queries_route_directly(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    result = await loaded_router.route("list reminders", {})

    assert result == "ok"
    loaded_router._execute_skill.assert_awaited_once_with(
        "reminder", "list reminders", {}
    )


@pytest.mark.asyncio
async def test_browser_queries_route_directly(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    result = await loaded_router.route("open website https://example.com", {})

    assert result == "ok"
    loaded_router._execute_skill.assert_awaited_once_with(
        "browser",
        "open website https://example.com",
        {},
    )


@pytest.mark.asyncio
async def test_identity_queries_and_declarations_route_to_memory(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    query_text = "Do you know what is my name?"
    assert await loaded_router.route(query_text, {}) == "ok"
    loaded_router._execute_skill.assert_awaited_with("memory_control", query_text, {})

    decl_text = (
        "My name is Sadish, please save it and keep telling yourself "
        "that my name is Sadish."
    )
    assert await loaded_router.route(decl_text, {}) == "ok"
    loaded_router._execute_skill.assert_awaited_with("memory_control", decl_text, {})


def test_generic_questions_do_not_fast_path_google_search(loaded_router):
    assert SkillsRegistry.match_skill("what is the capital of france") is None
    assert SkillsRegistry.match_skill("who is elon musk") is None


@pytest.mark.asyncio
async def test_google_search_falls_back_to_keyless_search(monkeypatch):
    from skills.google_search_skill import GoogleSearchSkill

    monkeypatch.delenv("YOUTUBE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_SEARCH_ENGINE_ID", raising=False)

    mock_search = AsyncMock(
        return_value=[
            {
                "title": "Python Docs",
                "snippet": "Official documentation",
                "url": "https://docs.python.org",
            }
        ]
    )
    monkeypatch.setattr("assistant.web_agent.quick_search_http", mock_search)

    skill = GoogleSearchSkill()
    result = await skill.handle("search for python docs", {})

    mock_search.assert_awaited_once_with("python docs", max_results=3)
    assert "Python Docs" in result
    assert "https://docs.python.org" in result


@pytest.mark.asyncio
async def test_domain_skills_outrank_generic_search_verbs(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    cases = {
        "look up my calendar": "calendar",
        "search for the weather": "weather",
        "search for a reminder": "reminder",
    }
    for phrase, expected in cases.items():
        assert await loaded_router.route(phrase, {}) == "ok"
        loaded_router._execute_skill.assert_awaited_with(expected, phrase, {})
        loaded_router._execute_skill.reset_mock()


def test_google_search_strips_longest_command_prefix():
    from skills.google_search_skill import GoogleSearchSkill

    cases = {
        "google for cats": "cats",
        "google search cats": "cats",
        "search google for cats": "cats",
        "search for cats": "cats",
        "look up cats": "cats",
        "google cats": "cats",
    }
    for raw, expected in cases.items():
        assert GoogleSearchSkill._clean_query(raw) == expected


@pytest.mark.asyncio
async def test_window_listing_and_switching_route_to_computer_use(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    for phrase in (
        "what windows are open",
        "which windows are open",
        "How many windows are open right now?",
        "Go to my brave tab. Go to my brave tab.",
        "switch to brave",
        "Focus on my brave window",
        "switch between windows",
        "next window",
        "close my current tab",
        "next tab",
    ):
        assert await loaded_router.route(phrase, {}) == "ok"
        loaded_router._execute_skill.assert_awaited_with("computer_use", phrase, {})


@pytest.mark.asyncio
async def test_computer_use_lists_switches_and_tabs_on_linux(monkeypatch):
    from unittest.mock import MagicMock

    from assistant.platform.base import WindowInfo
    from skills.computer_use_skill import ComputerUseSkill

    monkeypatch.setattr("skills.computer_use_skill.IS_WINDOWS", False)

    fake_windows = [
        WindowInfo(id="0x1", title="GitHub - Brave", app="brave-browser", workspace=1, pid=101),
        WindowInfo(id="0x2", title="voice-assistant", app="kitty", workspace=2, pid=202),
    ]
    backend = MagicMock()
    backend.list_windows.return_value = fake_windows
    backend.focus_window.return_value = True
    backend.cycle_window.return_value = fake_windows[1]
    backend.press_keys.return_value = True

    skill = ComputerUseSkill()
    monkeypatch.setattr(skill, "_backend", lambda: backend)

    listed = await skill.handle("which windows are open", {})
    assert "Open windows (2):" in listed
    assert "brave-browser — GitHub - Brave [ws 1]" in listed
    assert "kitty — voice-assistant [ws 2]" in listed

    switched = await skill.handle("Go to my brave tab. Go to my brave tab.", {})
    backend.focus_window.assert_called_with("brave")
    assert switched == "Switched to brave."

    focused = await skill.handle("Focus on my kitty window", {})
    backend.focus_window.assert_called_with("kitty")
    assert focused == "Switched to kitty."

    counted = await skill.handle("How many days Windows are open right now?", {})
    assert "Open windows (2):" in counted

    cycled = await skill.handle("switch between windows", {})
    backend.cycle_window.assert_called_with(reverse=False)
    assert "kitty" in cycled

    tab_next = await skill.handle("next tab", {})
    backend.press_keys.assert_called_with("ctrl+tab")
    assert tab_next == "Sent: ctrl+tab"

    tab_close = await skill.handle("close my current tab", {})
    backend.press_keys.assert_called_with("ctrl+w")
    assert tab_close == "Sent: ctrl+w"


@pytest.mark.asyncio
async def test_noisy_keywords_do_not_hijack_other_intents(loaded_router):
    loaded_router._execute_skill = AsyncMock(return_value="ok")

    # Specificity beats priority: "shut down" beats bare "time" / "sleep"
    assert await loaded_router.route("It's time to sleep, shut down my system.", {}) == "ok"
    loaded_router._execute_skill.assert_awaited_with(
        "computer_use", "It's time to sleep, shut down my system.", {}
    )

    # Conversational "go sleep", "Google", and garbled "brave" phrases fall back to LLM (None)
    loaded_router._execute_skill.reset_mock()
    for fallback_phrase in (
        "Okay, good night for now, go sleep, don't waste my system resources.",
        "What are the things you don't know that don't need to search Google?",
        "blue, blinding lights on, brave.",
        "the screen brightness is too high",
    ):
        assert await loaded_router.route(fallback_phrase, {}) is None
    loaded_router._execute_skill.assert_not_awaited()

    # Multi-word / domain-specific matches win over generic single words
    assert SkillsRegistry.match_skill("set an alarm clock for 7am").name == "reminder"
    assert SkillsRegistry.match_skill("copy file report.pdf to docs").name == "file_manager"
    assert SkillsRegistry.match_skill("what's on my schedule").name == "calendar"


@pytest.mark.asyncio
async def test_run_skill_passes_structured_args_to_the_skill(monkeypatch):
    router = SkillRouter()
    seen = {}

    class FakeSkill:
        async def handle_tool_call(self, args, context):
            seen["args"] = args
            return "launched"

    monkeypatch.setattr(router, "_get_skill_instance", lambda name: FakeSkill())

    result = await router.run_skill(
        "computer_use", {"command": "launch_app", "app": "chrome"}
    )

    assert result == "launched"
    assert seen["args"] == {"command": "launch_app", "app": "chrome"}


@pytest.mark.asyncio
async def test_run_skill_routes_through_tool_runner_so_the_gate_applies():
    calls = []

    class FakeResult:
        status = "ok"
        data = {"windows": []}
        summary = "listed"

    class FakeRunner:
        async def execute(self, name, args, user_intent, context):
            calls.append((name, args, user_intent))
            return FakeResult()

    router = SkillRouter(tool_runner=FakeRunner())

    result = await router.run_skill("desktop_agent", {"command": "list windows"})

    assert result == {"windows": []}
    assert calls == [("desktop_agent", {"command": "list windows"}, "list windows")]


@pytest.mark.asyncio
async def test_run_skill_reports_unavailable_skill(monkeypatch):
    router = SkillRouter()
    monkeypatch.setattr(router, "_get_skill_instance", lambda name: None)

    assert "not available" in await router.run_skill("no_such_skill", {})
