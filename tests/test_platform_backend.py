"""Contract tests for the Hyprland desktop backend.

The backend shells out to Omarchy tools. These tests put fake `hyprctl`,
`wtype`, `grim`, `wl-copy` and `wl-paste` executables on PATH, so the contract
is verified deterministically without a live compositor.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from assistant.platform import hyprland

CLIENTS = [
    {
        "address": "0xabc123",
        "title": "Firefox — Docs",
        "class": "firefox",
        "workspace": {"id": 2},
        "pid": 4242,
    },
    {
        "address": "0xdef456",
        "title": "foot",
        "class": "foot",
        "workspace": {"id": 1},
        "pid": 4343,
    },
]


def _tool(bindir: Path, name: str, body: str) -> None:
    path = bindir / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


@pytest.fixture()
def fake_tools(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    fixture = tmp_path / "clients.json"
    fixture.write_text(json.dumps(CLIENTS))

    log_env = f'BUDDY_TEST_LOG="{log}"\n'
    _tool(
        bindir,
        "hyprctl",
        log_env
        + 'echo "hyprctl $*" >> "$BUDDY_TEST_LOG"\n'
        + 'if [ "$1" = "clients" ]; then cat "' + str(fixture) + '"; fi\n'
        + 'if [ "$1" = "activewindow" ]; then printf \'%s\' \'' + json.dumps(CLIENTS[0]) + "'; fi\n",
    )
    _tool(
        bindir,
        "wtype",
        log_env
        + 'echo "wtype $*" >> "$BUDDY_TEST_LOG"\n'
        + 'if [ "$1" = "-" ]; then cat > "' + str(tmp_path / "typed.txt") + '"; fi\n',
    )
    _tool(bindir, "grim", log_env + 'echo "grim $*" >> "$BUDDY_TEST_LOG"\nprintf "PNGDATA"\n')
    _tool(
        bindir,
        "wl-copy",
        log_env
        + 'echo "wl-copy" >> "$BUDDY_TEST_LOG"\n'
        + 'cat > "' + str(tmp_path / "clipboard.txt") + '"\n',
    )
    _tool(bindir, "wl-paste", "printf 'clipboard text'")
    _tool(bindir, "notify-send", log_env + 'echo "notify-send $*" >> "$BUDDY_TEST_LOG"\n')
    _tool(bindir, "playerctl", log_env + 'echo "playerctl $*" >> "$BUDDY_TEST_LOG"\n')
    _tool(bindir, "wpctl", log_env + 'echo "wpctl $*" >> "$BUDDY_TEST_LOG"\n')

    monkeypatch.setenv("PATH", f"{bindir}:{Path('/usr/bin')}")
    backend = hyprland.HyprlandBackend()
    return backend, log, tmp_path


def _calls(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


def test_capabilities(fake_tools):
    backend, _, _ = fake_tools
    caps = backend.capabilities()
    assert {"apps", "windows", "typing", "keys", "clipboard", "screenshot"} <= caps


def test_list_windows(fake_tools):
    backend, _, _ = fake_tools
    windows = backend.list_windows()
    assert [w.title for w in windows] == ["Firefox — Docs", "foot"]
    assert windows[0].workspace == 2
    assert windows[0].pid == 4242


def test_focus_and_close_window(fake_tools):
    backend, log, _ = fake_tools
    assert backend.focus_window("firefox")
    assert backend.close_window("0xdef456")
    calls = _calls(log)
    assert 'hyprctl dispatch hl.dsp.focus({ window = "address:0xabc123" })' in calls
    assert 'hyprctl dispatch hl.dsp.window.close({ window = "address:0xdef456" })' in calls


def test_move_window(fake_tools):
    backend, log, _ = fake_tools
    assert backend.move_window("foot", 3)
    assert 'hyprctl dispatch hl.dsp.window.move({ workspace = "3", window = "address:0xdef456" })' in _calls(log)


def test_type_text(fake_tools):
    backend, _, tmp_path = fake_tools
    assert backend.type_text("hello world")
    assert (tmp_path / "typed.txt").read_text() == "hello world"


def test_press_keys(fake_tools):
    backend, log, _ = fake_tools
    assert backend.press_keys("ctrl+shift+t")
    assert "wtype -M ctrl -M shift -k t -m shift -m ctrl" in _calls(log)


def test_press_keys_named_key(fake_tools):
    backend, log, _ = fake_tools
    assert backend.press_keys("alt+enter")
    assert "wtype -M alt -k Return -m alt" in _calls(log)


def test_clipboard_roundtrip(fake_tools):
    backend, _, tmp_path = fake_tools
    assert backend.clipboard_get() == "clipboard text"
    assert backend.clipboard_set("new text")
    assert (tmp_path / "clipboard.txt").read_text() == "new text"


def test_screenshot(fake_tools):
    backend, log, _ = fake_tools
    assert backend.screenshot() == b"PNGDATA"
    assert "grim -t png -" in _calls(log)
    assert backend.screenshot((10, 20, 300, 200)) == b"PNGDATA"
    assert "grim -t png -g 10,20 300x200 -" in _calls(log)


def test_media_and_volume(fake_tools):
    backend, log, _ = fake_tools
    assert backend.media("play")
    assert backend.media("next")
    assert backend.volume(5)
    assert backend.volume(-10)
    calls = _calls(log)
    assert "playerctl play" in calls
    assert "playerctl next" in calls
    assert "wpctl set-volume @DEFAULT_AUDIO_SINK@ 5%+" in calls
    assert "wpctl set-volume @DEFAULT_AUDIO_SINK@ 10%-" in calls


def test_notify(fake_tools):
    backend, log, _ = fake_tools
    assert backend.notify("Buddy", "hello")
    assert "notify-send Buddy hello" in _calls(log)


def test_open_app_from_desktop_file(tmp_path, monkeypatch):
    apps_dir = tmp_path / "applications"
    apps_dir.mkdir()
    (apps_dir / "firefox.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %U\n"
    )
    (apps_dir / "hidden.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Hidden\nExec=hidden\nNoDisplay=true\n"
    )
    monkeypatch.setattr(hyprland, "DESKTOP_DIRS", (apps_dir,))

    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    _tool(bindir, "hyprctl", f'echo "hyprctl $*" >> "{log}"\n')
    monkeypatch.setenv("PATH", f"{bindir}:{Path('/usr/bin')}")

    backend = hyprland.HyprlandBackend()
    assert backend.open_app("firefox")
    assert 'hyprctl dispatch hl.dsp.exec_cmd("firefox")' in _calls(log)
    assert not backend.open_app("hidden")
    assert "hidden" not in backend._app_table()


def test_cycle_window_and_browser_alias(fake_tools):
    backend, log, _ = fake_tools

    active = backend.active_window()
    assert active is not None
    assert active.id == "0xabc123"

    cycled = backend.cycle_window()
    assert cycled is not None
    assert cycled.id == "0xdef456"

    assert backend.focus_window("browser")
    calls = _calls(log)
    assert 'hyprctl dispatch hl.dsp.focus({ window = "address:0xdef456" })' in calls
    assert 'hyprctl dispatch hl.dsp.focus({ window = "address:0xabc123" })' in calls
