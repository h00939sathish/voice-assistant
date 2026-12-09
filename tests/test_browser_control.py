from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def test_browser_skill_normalizes_youtube_play_phrase():
    from skills.browser_skill import BrowserSkill

    res = BrowserSkill._normalize_command(
        "open chrome and search for youtube in it search blinding lights song and play"
    )
    assert res["tool_name"] == "browser_play_youtube"
    assert res["query"].lower() == "blinding lights"


def test_browser_skill_normalizes_plain_browser_open():
    from skills.browser_skill import BrowserSkill

    assert BrowserSkill._normalize_command("open chrome")["tool_name"] == "browser_open"
    assert BrowserSkill._normalize_command("open brave")["tool_name"] == "browser_open"


def test_computer_use_classifies_youtube_play_before_launch():
    from skills.computer_use_skill import ComputerUseSkill

    skill = ComputerUseSkill()
    intent = skill._classify_intent(
        "open chrome and search for youtube in it search blinding lights song and play"
    )
    assert intent is not None
    assert intent["type"] == "app_command"
    assert intent["action"] == "play_youtube"
    assert intent["query"].lower() == "blinding lights"


@pytest.mark.asyncio
async def test_browser_extract_text_caps_output_for_4k_context():
    from skills.browser_skill import BrowserSkill

    fake_page = MagicMock()
    fake_page.title = AsyncMock(return_value="Example Page")
    fake_page.url = "https://example.com"
    fake_page.evaluate = AsyncMock(return_value="word " * 2000)
    fake_page.is_closed = MagicMock(return_value=False)

    with patch.object(BrowserSkill, "_ensure_browser", new=AsyncMock()):
        BrowserSkill._page = fake_page
        try:
            out = await BrowserSkill().handle_tool_call({"tool_name": "browser_extract_text"})
        finally:
            BrowserSkill._page = None

    assert out.startswith("Title: Example Page\nURL: https://example.com\n")
    # Body portion is capped well below the old 8000-char limit so 4k context isn't blown.
    assert len(out) <= 2000


def test_hyprland_open_app_aliases_chrome_to_brave():
    from assistant.platform.hyprland import HyprlandBackend

    backend = HyprlandBackend()
    backend._apps = {}
    with (
        patch("assistant.platform.hyprland.shutil.which", side_effect=lambda b: "/usr/bin/brave" if b == "brave" else None),
        patch.object(backend, "_dispatch_exec", return_value=True) as mock_exec,
    ):
        assert backend.open_app("chrome") is True
        mock_exec.assert_called_once_with(["/usr/bin/brave"])


@pytest.mark.asyncio
async def test_skill_router_routes_compound_browser_youtube_directly():
    from assistant.skill_router import SkillRouter

    router = SkillRouter()
    router.load_skills()
    router._execute_skill = AsyncMock(return_value="Playing 'Blinding Lights' in Brave.")

    result = await router.route(
        "open chrome and search for youtube in it search blinding lights song and play",
        {},
    )
    assert result == "Playing 'Blinding Lights' in Brave."
    router._execute_skill.assert_awaited_once()


def test_browser_skill_youtube_normalization_preserves_word_substrings():
    from skills.browser_skill import BrowserSkill

    res = BrowserSkill._normalize_command("PLAY Coldplay Display ON YOUTUBE")
    assert res["tool_name"] == "browser_play_youtube"
    assert res["query"] == "Coldplay Display"


@pytest.mark.asyncio
async def test_resolve_youtube_video_passes_end_of_options_to_ytdlp():
    from skills import browser_skill

    captured: list[tuple[str, ...]] = []

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return b"Title\nhttps://www.youtube.com/watch?v=dQw4w9WgXcQ\n", b""

    async def fake_exec(*args, **kwargs):
        captured.append(args)
        return FakeProc()

    with (
        patch.object(browser_skill, "_resolve_youtube_html", new=AsyncMock(return_value=None)),
        patch.object(browser_skill.shutil, "which", return_value="/usr/bin/yt-dlp"),
        patch.object(browser_skill.asyncio, "create_subprocess_exec", side_effect=fake_exec),
    ):
        res = await browser_skill.resolve_youtube_video("--exec touch pwned")

    assert res == ("Title", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert captured and "--" in captured[0]
    sep_idx = captured[0].index("--")
    assert captured[0][sep_idx + 1] == "--exec touch pwned"


@pytest.mark.asyncio
async def test_browser_harness_handle_tool_call_reports_missing_dir(tmp_path, monkeypatch):
    from skills import browser_harness_skill

    monkeypatch.setattr(browser_harness_skill, "HARNESS_PATH", str(tmp_path / "missing"))
    skill = browser_harness_skill.BrowserHarnessSkill()
    out = await skill.handle_tool_call({"code": "print('ok')"})
    assert out.startswith("Error: browser-harness not installed")
