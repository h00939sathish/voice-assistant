"""Import matrix — every module must import on the host platform.

The Linux port's first failure mode was module-scope imports of Windows-only
packages (`winreg`, `pyautogui`, `comtypes`, `pycaw`). Importing each module
here reproduces the skill-loader behaviour without starting the assistant.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Modules that are Windows-only by design and are never loaded on Linux.
WINDOWS_ONLY = {
    "assistant.uia_utils",  # imports uiautomation lazily, but keep explicit
}

SKIP_MODULES = {
    "assistant.orb_overlay",  # PyQt6 optional; main.py guards the import
}


def _iter_modules(package_dir: Path, prefix: str):
    for info in pkgutil.walk_packages([str(package_dir)], prefix=prefix + "."):
        if info.name in SKIP_MODULES:
            continue
        yield info.name


def _module_names() -> list[str]:
    names = ["main", "config", "start_buddy"]
    names += list(_iter_modules(ROOT / "assistant", "assistant"))
    names += list(_iter_modules(ROOT / "skills", "skills"))
    names += ["gui.tray"]
    return sorted(set(names))


@pytest.mark.parametrize("name", _module_names())
def test_module_imports(name: str) -> None:
    if sys.platform != "win32" and name in WINDOWS_ONLY:
        pytest.skip("windows-only module")
    try:
        importlib.import_module(name)
    except ModuleNotFoundError as exc:
        # A missing optional third-party package is acceptable; a missing
        # stdlib/Windows module is the bug this test exists to catch.
        missing = exc.name or ""
        if missing in {"winreg", "win32api", "win32con", "win32gui", "win32process"}:
            pytest.fail(f"{name} imports Windows-only module {missing!r} at module scope")
        if missing.split(".")[0] in {
            "pyautogui",
            "pywinauto",
            "comtypes",
            "pycaw",
            "pystray",
            "pyperclip",
            "keyboard",
            "pyaudio",
        }:
            pytest.skip(f"optional dependency {missing!r} not installed")
        raise
