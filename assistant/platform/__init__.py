"""Desktop backends. Pick the right one for the current session."""

from __future__ import annotations

import logging
import os
import sys

from assistant.platform.base import DesktopBackend, DesktopUnavailableError, WindowInfo

logger = logging.getLogger("buddy.platform")

_backend: DesktopBackend | None = None


def get_backend(refresh: bool = False) -> DesktopBackend:
    global _backend
    if _backend is not None and not refresh:
        return _backend

    if sys.platform == "win32":
        from assistant.platform.windows import WindowsBackend

        _backend = WindowsBackend()
    elif os.getenv("HYPRLAND_INSTANCE_SIGNATURE"):
        from assistant.platform.hyprland import HyprlandBackend

        _backend = HyprlandBackend()
    else:
        from assistant.platform.unsupported import UnsupportedBackend

        logger.warning("No desktop backend for this session; desktop skills disabled")
        _backend = UnsupportedBackend()
    return _backend


def reset_backend() -> None:
    """Drop the cached backend (tests and session changes)."""
    global _backend
    _backend = None


__all__ = [
    "DesktopBackend",
    "DesktopUnavailableError",
    "WindowInfo",
    "get_backend",
    "reset_backend",
]
