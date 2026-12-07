"""Backend for sessions with no supported desktop integration (TTY, ssh)."""

from __future__ import annotations

from assistant.platform.base import DesktopUnavailableError


class UnsupportedBackend:
    name = "unsupported"

    def capabilities(self) -> set[str]:
        return set()

    def _fail(self, *_args, **_kwargs):
        raise DesktopUnavailableError(
            "Desktop control is not available in this session "
            "(no Hyprland, no Windows desktop)"
        )

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return self._fail
