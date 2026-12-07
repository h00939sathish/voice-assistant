"""Desktop backend protocol — one seam between Buddy and the OS.

Skills talk to this interface instead of importing Windows automation
libraries directly. ``hyprland.py`` implements it for Wayland/Hyprland and
``windows.py`` delegates to the existing (unchanged) Windows code paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class WindowInfo:
    id: str
    title: str
    app: str
    workspace: int | None = None
    pid: int | None = None


class DesktopUnavailableError(RuntimeError):
    """Raised when an action is not supported by the current desktop."""


@runtime_checkable
class DesktopBackend(Protocol):
    name: str

    def capabilities(self) -> set[str]: ...

    # Applications and windows
    def open_app(self, name: str) -> bool: ...
    def list_windows(self) -> list[WindowInfo]: ...
    def focus_window(self, match: str) -> bool: ...
    def close_window(self, match: str) -> bool: ...
    def move_window(self, match: str, workspace: int) -> bool: ...

    # Input
    def type_text(self, text: str) -> bool: ...
    def press_keys(self, combo: str) -> bool: ...
    def click(self, x: int, y: int, button: str = "left") -> bool: ...

    # Screen and clipboard
    def screenshot(self, region: tuple[int, int, int, int] | None = None) -> bytes: ...
    def clipboard_get(self) -> str: ...
    def clipboard_set(self, text: str) -> bool: ...

    # System
    def notify(self, title: str, body: str) -> bool: ...
    def media(self, action: str) -> bool: ...
    def volume(self, delta: int) -> bool: ...


CAPABILITIES = {
    "apps",
    "windows",
    "typing",
    "keys",
    "clipboard",
    "screenshot",
    "notify",
    "media",
    "volume",
    "mouse",
    "accessibility",
}
