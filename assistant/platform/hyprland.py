"""Hyprland/Wayland implementation of the desktop backend.

Everything here shells out to tools that ship with Omarchy: ``hyprctl``,
``wtype``, ``grim``, ``wl-copy``/``wl-paste``, ``notify-send``, ``wpctl``,
``playerctl`` and (for pointer input) ``ydotool``.
"""

from __future__ import annotations

import configparser
import json
import logging
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from assistant.platform.base import DesktopUnavailableError, WindowInfo

logger = logging.getLogger("buddy.platform.hyprland")

DESKTOP_DIRS = (
    Path("/usr/share/applications"),
    Path("/usr/local/share/applications"),
    Path.home() / ".local/share/applications",
)

# pyautogui/Windows key names -> libxkbcommon keysyms
_KEY_ALIASES = {
    "enter": "Return",
    "return": "Return",
    "esc": "Escape",
    "escape": "Escape",
    "tab": "Tab",
    "space": "space",
    "backspace": "BackSpace",
    "delete": "Delete",
    "del": "Delete",
    "insert": "Insert",
    "home": "Home",
    "end": "End",
    "pageup": "Prior",
    "pagedown": "Next",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "capslock": "Caps_Lock",
    "printscreen": "Print",
}

_MODIFIERS = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "alt": "alt",
    "shift": "shift",
    "win": "win",
    "windows": "win",
    "super": "win",
    "meta": "win",
    "cmd": "win",
    "logo": "logo",
}


def _run(args: list[str], *, input_text: str | None = None, timeout: float = 5.0):
    try:
        return subprocess.run(
            args,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("command failed %s: %s", args, exc)
        return None


def _lua_str(value: str) -> str:
    """Quote a Python string as a Lua string literal."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def _dispatch(expression: str) -> bool:
    """Run a Hyprland 0.57+ Lua dispatcher expression."""
    result = _run(["hyprctl", "dispatch", expression])
    return bool(result and result.returncode == 0)


def _desktop_exec(command: str) -> list[str]:
    """Strip .desktop field codes (%U, %f, ...) from an Exec line."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return []
    return [p for p in parts if not (p.startswith("%") and len(p) == 2)]


def parse_desktop_file(path: Path) -> dict[str, str] | None:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    entry = parser["Desktop Entry"]
    if entry.get("Type", "Application") != "Application":
        return None
    if entry.get("NoDisplay", "false").strip().lower() == "true":
        return None
    exec_line = entry.get("Exec", "").strip()
    if not exec_line:
        return None
    return {
        "name": entry.get("Name", path.stem).strip(),
        "exec": exec_line,
        "terminal": entry.get("Terminal", "false").strip().lower(),
        "icon": entry.get("Icon", ""),
        "file": str(path),
    }


def scan_desktop_apps() -> dict[str, dict[str, str]]:
    """Return ``{lowercase name: entry}`` plus ``{file stem: entry}`` aliases."""
    apps: dict[str, dict[str, str]] = {}
    for directory in DESKTOP_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.desktop")):
            entry = parse_desktop_file(path)
            if entry is None:
                continue
            apps.setdefault(entry["name"].lower(), entry)
            apps.setdefault(path.stem.lower(), entry)
    return apps


class HyprlandBackend:
    name = "hyprland"

    def __init__(self) -> None:
        self._apps: dict[str, dict[str, str]] | None = None

    # -- capability discovery ------------------------------------------------

    def capabilities(self) -> set[str]:
        caps = {"apps", "windows"}
        if shutil.which("wtype"):
            caps |= {"typing", "keys"}
        if shutil.which("grim"):
            caps.add("screenshot")
        if shutil.which("wl-copy") and shutil.which("wl-paste"):
            caps.add("clipboard")
        if shutil.which("notify-send"):
            caps.add("notify")
        if shutil.which("playerctl"):
            caps.add("media")
        if shutil.which("wpctl"):
            caps.add("volume")
        if shutil.which("ydotool"):
            caps.add("mouse")
        return caps

    def _require(self, capability: str) -> None:
        if capability not in self.capabilities():
            raise DesktopUnavailableError(
                f"'{capability}' needs a tool that is not installed "
                "(see docs/plans/2026-12-07-linux-port.md)"
            )

    # -- applications --------------------------------------------------------

    def _app_table(self) -> dict[str, dict[str, str]]:
        if self._apps is None:
            self._apps = scan_desktop_apps()
        return self._apps

    def open_app(self, name: str) -> bool:
        query = name.strip().lower()
        table = self._app_table()
        entry = table.get(query)
        if entry is None:
            for key, candidate in table.items():
                if query in key:
                    entry = candidate
                    break
        if entry is not None:
            argv = _desktop_exec(entry["exec"])
            if not argv:
                return False
            if entry.get("terminal") == "true":
                argv = ["foot", "-e", *argv]
            return self._dispatch_exec(argv)

        # Common browser aliases on Linux when "chrome" / "browser" is requested
        if query in {"chrome", "google chrome", "google-chrome", "browser"}:
            for candidate_bin in ("google-chrome-stable", "google-chrome", "brave", "omarchy-launch-browser", "chromium"):
                resolved = shutil.which(candidate_bin)
                if resolved:
                    return self._dispatch_exec([resolved])

        binary = shutil.which(query)
        if binary:
            return self._dispatch_exec([binary])
        return False

    def open_url(self, url: str, browser: str | None = None) -> bool:
        clean = (url or "").strip()
        if not clean:
            return False
        if not clean.lower().startswith(("http://", "https://")):
            clean = "https://" + clean
        preferred = (browser or "").strip().lower()
        if preferred in {"chrome", "google chrome", "brave"}:
            for candidate_bin in ("google-chrome-stable", "google-chrome", "brave"):
                resolved = shutil.which(candidate_bin)
                if resolved:
                    return self._dispatch_exec([resolved, clean])
        for launcher in ("omarchy-launch-browser", "brave", "chromium", "xdg-open"):
            resolved = shutil.which(launcher)
            if resolved:
                return self._dispatch_exec([resolved, clean])
        return False

    def _dispatch_exec(self, argv: list[str]) -> bool:
        command = shlex.join(argv)
        if _dispatch(f"hl.dsp.exec_cmd({_lua_str(command)})"):
            return True
        # Older Hyprland releases still accept the legacy dispatch form.
        result = _run(["hyprctl", "dispatch", "exec", "--", command])
        return bool(result and result.returncode == 0)

    # -- windows -------------------------------------------------------------

    def _clients(self) -> list[WindowInfo]:
        result = _run(["hyprctl", "clients", "-j"])
        if result is None or result.returncode != 0:
            return []
        try:
            data = json.loads(result.stdout or "[]")
        except json.JSONDecodeError:
            return []
        windows = []
        for item in data:
            workspace = item.get("workspace") or {}
            windows.append(
                WindowInfo(
                    id=str(item.get("address", "")),
                    title=str(item.get("title", "")),
                    app=str(item.get("class") or item.get("initialClass") or ""),
                    workspace=workspace.get("id"),
                    pid=item.get("pid"),
                )
            )
        return windows

    def list_windows(self) -> list[WindowInfo]:
        return self._clients()

    def active_window(self) -> WindowInfo | None:
        result = _run(["hyprctl", "activewindow", "-j"])
        if result is None or result.returncode != 0:
            return None
        try:
            item = json.loads(result.stdout or "{}")
        except json.JSONDecodeError:
            return None
        addr = str(item.get("address", ""))
        if not addr:
            return None
        workspace = item.get("workspace") or {}
        return WindowInfo(
            id=addr,
            title=str(item.get("title", "")),
            app=str(item.get("class") or item.get("initialClass") or ""),
            workspace=workspace.get("id"),
            pid=item.get("pid"),
        )

    def _match(self, match: str) -> WindowInfo | None:
        needle = match.strip().lower()
        if not needle:
            return None
        clients = self._clients()
        for window in clients:
            if needle == window.id.lower():
                return window
        for window in clients:
            if needle in window.title.lower() or needle in window.app.lower():
                return window
        if needle == "browser":
            for alias in ("brave", "chrome", "chromium", "firefox"):
                for window in clients:
                    if alias in window.app.lower() or alias in window.title.lower():
                        return window
        return None

    def _focus_address(self, address: str) -> bool:
        if _dispatch(f'hl.dsp.focus({{ window = "address:{address}" }})'):
            return True
        result = _run(
            ["hyprctl", "dispatch", "focuswindow", f"address:{address}"]
        )
        return bool(result and result.returncode == 0)

    def focus_window(self, match: str) -> bool:
        window = self._match(match)
        if window is None:
            return False
        return self._focus_address(window.id)

    def cycle_window(self, reverse: bool = False) -> WindowInfo | None:
        """Focus the next (or previous) open window and return it."""
        windows = self._clients()
        if not windows:
            return None
        if len(windows) == 1:
            return windows[0] if self._focus_address(windows[0].id) else None
        active = self.active_window()
        step = -1 if reverse else 1
        target_idx = 0
        if active is not None:
            for idx, win in enumerate(windows):
                if win.id == active.id:
                    target_idx = (idx + step) % len(windows)
                    break
        target = windows[target_idx]
        if self._focus_address(target.id):
            return target
        return None

    def close_window(self, match: str) -> bool:
        window = self._match(match)
        if window is None:
            return False
        if _dispatch(f'hl.dsp.window.close({{ window = "address:{window.id}" }})'):
            return True
        result = _run(
            ["hyprctl", "dispatch", "closewindow", f"address:{window.id}"]
        )
        return bool(result and result.returncode == 0)

    def move_window(self, match: str, workspace: int) -> bool:
        window = self._match(match)
        if window is None:
            return False
        expression = (
            f'hl.dsp.window.move({{ workspace = "{workspace}", '
            f'window = "address:{window.id}" }})'
        )
        if _dispatch(expression):
            return True
        result = _run(
            [
                "hyprctl",
                "dispatch",
                "movetoworkspace",
                f"{workspace},address:{window.id}",
            ]
        )
        return bool(result and result.returncode == 0)

    # -- input ---------------------------------------------------------------

    def type_text(self, text: str) -> bool:
        self._require("typing")
        result = _run(["wtype", "-"], input_text=text, timeout=20)
        return bool(result and result.returncode == 0)

    @staticmethod
    def _key_name(token: str) -> str:
        lowered = token.strip().lower()
        if lowered in _KEY_ALIASES:
            return _KEY_ALIASES[lowered]
        if len(token) == 1:
            return token.lower()
        if lowered.startswith("f") and lowered[1:].isdigit():
            return lowered.upper()
        return token

    def press_keys(self, combo: str) -> bool:
        self._require("keys")
        tokens = [t for t in combo.replace("+", " ").split() if t]
        if not tokens:
            return False
        key = self._key_name(tokens[-1])
        mods = [_MODIFIERS[t.lower()] for t in tokens[:-1] if t.lower() in _MODIFIERS]
        args = ["wtype"]
        for mod in mods:
            args += ["-M", mod]
        args += ["-k", key]
        for mod in reversed(mods):
            args += ["-m", mod]
        result = _run(args)
        return bool(result and result.returncode == 0)

    def click(self, x: int, y: int, button: str = "left") -> bool:
        if "mouse" not in self.capabilities():
            return False
        codes = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}
        code = codes.get(button.lower(), "0xC0")
        env = dict(os.environ)
        env.setdefault("YDOTOOL_SOCKET", "/run/ydotoold.socket")
        try:
            moved = subprocess.run(
                ["ydotool", "mousemove", "--absolute", str(x), str(y)],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env=env,
            )
            if moved.returncode != 0:
                return False
            clicked = subprocess.run(
                ["ydotool", "click", code],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("ydotool failed: %s", exc)
            return False
        return clicked.returncode == 0

    # -- screen and clipboard ------------------------------------------------

    def screenshot(self, region: tuple[int, int, int, int] | None = None) -> bytes:
        self._require("screenshot")
        args = ["grim", "-t", "png"]
        if region is not None:
            x, y, width, height = region
            args += ["-g", f"{x},{y} {width}x{height}"]
        args.append("-")
        try:
            result = subprocess.run(
                args, capture_output=True, timeout=20, check=False
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("grim failed: %s", exc)
            return b""
        if result.returncode != 0:
            return b""
        return result.stdout

    def clipboard_get(self) -> str:
        self._require("clipboard")
        result = _run(["wl-paste", "--no-newline"], timeout=5)
        if result is None or result.returncode != 0:
            return ""
        return result.stdout

    def clipboard_set(self, text: str) -> bool:
        self._require("clipboard")
        # wl-copy forks a child that keeps serving the clipboard and inherits
        # stdio. Do not capture its output, or the pipe never reaches EOF and
        # subprocess.run waits for the timeout. (-f is the opposite: foreground.)
        try:
            result = subprocess.run(
                ["wl-copy"],
                input=text,
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("wl-copy failed: %s", exc)
            return False
        return result.returncode == 0

    # -- system --------------------------------------------------------------

    def notify(self, title: str, body: str) -> bool:
        self._require("notify")
        result = _run(["notify-send", title, body])
        return bool(result and result.returncode == 0)

    def media(self, action: str) -> bool:
        self._require("media")
        commands = {
            "play": "play",
            "pause": "pause",
            "playpause": "play-pause",
            "play-pause": "play-pause",
            "next": "next",
            "previous": "previous",
            "prev": "previous",
            "stop": "stop",
        }
        command = commands.get(action.lower())
        if command is None:
            return False
        result = _run(["playerctl", command])
        return bool(result and result.returncode == 0)

    def volume(self, delta: int) -> bool:
        self._require("volume")
        if delta == 0:
            result = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
            return bool(result and result.returncode == 0)
        step = f"{abs(delta)}%{'+' if delta > 0 else '-'}"
        result = _run(
            ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", step]
        )
        return bool(result and result.returncode == 0)
