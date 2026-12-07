"""Windows backend — delegates to the existing, unchanged automation code.

Nothing here is used on Linux; it exists so skills can share one interface.
The legacy modules (``app_controller``, ``app_scanner``, ``uia_utils``) keep
their current behaviour and tests.
"""

from __future__ import annotations

import io
import logging

from assistant.platform.base import DesktopUnavailableError, WindowInfo

logger = logging.getLogger("buddy.platform.windows")


class WindowsBackend:
    name = "windows"

    def capabilities(self) -> set[str]:
        return {
            "apps",
            "windows",
            "typing",
            "keys",
            "clipboard",
            "screenshot",
            "volume",
        }

    def _controller(self):
        from assistant.app_controller import AppController

        return AppController()

    def _require(self, capability: str) -> None:
        if capability not in self.capabilities():
            raise DesktopUnavailableError(f"'{capability}' is not available on Windows yet")

    def open_app(self, name: str) -> bool:
        try:
            result = self._controller().launch_by_name(name)
        except Exception as exc:  # noqa: BLE001 - automation must not crash a turn
            logger.warning("open_app(%s) failed: %s", name, exc)
            return False
        return bool(result)

    def list_windows(self) -> list[WindowInfo]:
        try:
            import win32gui
        except ImportError:
            return []

        windows: list[WindowInfo] = []

        def _collect(handle, _extra):
            if not win32gui.IsWindowVisible(handle):
                return
            title = win32gui.GetWindowText(handle)
            if not title:
                return
            windows.append(
                WindowInfo(
                    id=str(handle),
                    title=title,
                    app=win32gui.GetClassName(handle),
                )
            )

        win32gui.EnumWindows(_collect, None)
        return windows

    def _match(self, match: str) -> WindowInfo | None:
        needle = match.strip().lower()
        for window in self.list_windows():
            if needle in window.title.lower():
                return window
        return None

    def focus_window(self, match: str) -> bool:
        window = self._match(match)
        if window is None:
            return False
        try:
            controller = self._controller()
            return bool(controller.focus_window(int(window.id)))
        except Exception as exc:  # noqa: BLE001
            logger.warning("focus_window(%s) failed: %s", match, exc)
            return False

    def close_window(self, match: str) -> bool:
        window = self._match(match)
        if window is None:
            return False
        try:
            import win32con
            import win32gui

            win32gui.PostMessage(int(window.id), win32con.WM_CLOSE, 0, 0)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("close_window(%s) failed: %s", match, exc)
            return False

    def move_window(self, match: str, workspace: int) -> bool:
        return False

    def type_text(self, text: str) -> bool:
        try:
            import pyautogui

            pyautogui.write(text, interval=0.02)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("type_text failed: %s", exc)
            return False

    def press_keys(self, combo: str) -> bool:
        try:
            import pyautogui

            keys = [k.strip() for k in combo.replace("+", " ").split() if k.strip()]
            if not keys:
                return False
            pyautogui.hotkey(*keys)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("press_keys(%s) failed: %s", combo, exc)
            return False

    def click(self, x: int, y: int, button: str = "left") -> bool:
        try:
            import pyautogui

            pyautogui.click(x, y, button=button)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("click(%s,%s) failed: %s", x, y, exc)
            return False

    def screenshot(self, region: tuple[int, int, int, int] | None = None) -> bytes:
        try:
            import pyautogui

            image = pyautogui.screenshot(region=region)
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            return buffer.getvalue()
        except Exception as exc:  # noqa: BLE001
            logger.warning("screenshot failed: %s", exc)
            return b""

    def clipboard_get(self) -> str:
        try:
            import pyperclip

            return pyperclip.paste()
        except Exception:  # noqa: BLE001
            return ""

    def clipboard_set(self, text: str) -> bool:
        try:
            import pyperclip

            pyperclip.copy(text)
            return True
        except Exception:  # noqa: BLE001
            return False

    def notify(self, title: str, body: str) -> bool:
        return False

    def media(self, action: str) -> bool:
        keys = {
            "play": "playpause",
            "pause": "playpause",
            "playpause": "playpause",
            "play-pause": "playpause",
            "next": "nexttrack",
            "previous": "prevtrack",
            "prev": "prevtrack",
        }
        key = keys.get(action.lower())
        if key is None:
            return False
        try:
            import pyautogui

            pyautogui.press(key)
            return True
        except Exception:  # noqa: BLE001
            return False

    def volume(self, delta: int) -> bool:
        try:
            controller = self._controller()
            if controller.volume is None:
                return False
            current = controller.volume.GetMasterVolumeLevelScalar()
            target = min(1.0, max(0.0, current + delta / 100.0))
            controller.volume.SetMasterVolumeLevelScalar(target, None)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("volume(%s) failed: %s", delta, exc)
            return False
