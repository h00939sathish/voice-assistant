#!/usr/bin/env python3
"""Buddy Linux doctor — verifies the runtime before you try to talk to it.

Usage: .venv/bin/python scripts/doctor.py
Exit code 0 when every required check passes.
"""

from __future__ import annotations

import importlib
import os
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OK, WARN, FAIL = "PASS", "WARN", "FAIL"
results: list[tuple[str, str, str]] = []


def check(name: str, fn) -> None:
    try:
        status, detail = fn()
    except Exception as exc:  # noqa: BLE001 - doctor must never crash
        status, detail = FAIL, f"{type(exc).__name__}: {exc}"
    results.append((status, name, detail))


def python_check():
    v = sys.version_info
    if (v.major, v.minor) < (3, 11):
        return FAIL, f"python {v.major}.{v.minor} (need >=3.11)"
    if (v.major, v.minor) >= (3, 14):
        return WARN, f"python {v.major}.{v.minor} (3.12 recommended)"
    return OK, f"python {v.major}.{v.minor}.{v.micro}"


def venv_check():
    if sys.prefix == sys.base_prefix:
        return FAIL, "not running inside the project venv"
    return OK, sys.prefix


MODULES = [
    "torch",
    "faster_whisper",
    "openwakeword",
    "silero_vad",
    "sounddevice",
    "edge_tts",
    "ollama",
    "PyQt6",
    "PIL",
    "pystray",
    "pyperclip",
    "flask",
    "fastapi",
    "sqlite_vec",
]


def module_check(name: str):
    def inner():
        importlib.import_module(name)
        return OK, "importable"

    return inner


def ollama_check():
    host = os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    try:
        with urllib.request.urlopen(f"{host}/api/tags", timeout=3) as resp:
            import json

            data = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return FAIL, f"server unreachable at {host} ({type(exc).__name__})"
    names = {m.get("name", "") for m in data.get("models", [])}
    wanted = os.getenv("OLLAMA_MODELS", "buddy-qwen4b").split(",")[0].strip()
    if wanted in names or f"{wanted}:latest" in names:
        return OK, f"server up, {wanted} present"
    return WARN, f"server up, but {wanted} not in {sorted(names)[:4]}"


def audio_check():
    import sounddevice as sd

    dev = sd.query_devices(kind="input")
    return OK, f"{dev['name'][:48]} (default input)"


def wake_model_check():
    import openwakeword

    root = Path(openwakeword.__file__).parent / "resources" / "models"
    if root.exists() and any(root.glob("*.onnx")):
        return OK, f"wake models in {root}"
    return WARN, "wake models not downloaded yet (first run fetches them)"


TOOLS = {
    "hyprctl": True,
    "grim": True,
    "wtype": True,
    "wl-copy": True,
    "notify-send": True,
    "wpctl": True,
    "ydotool": False,
    "playerctl": False,
}


def run_tool_checks():
    for tool, required in TOOLS.items():
        path = shutil.which(tool)
        if path:
            results.append((OK, f"tool:{tool}", path))
        else:
            results.append((FAIL if required else WARN, f"tool:{tool}", "missing"))


def session_check():
    session = os.getenv("XDG_SESSION_TYPE", "unknown")
    compositor = "hyprland" if os.getenv("HYPRLAND_INSTANCE_SIGNATURE") else "unknown"
    if session == "wayland" and compositor == "hyprland":
        return OK, "wayland / hyprland"
    return WARN, f"{session} / {compositor}"


def main() -> int:
    check("python", python_check)
    check("venv", venv_check)
    for name in MODULES:
        check(f"module:{name}", module_check(name))
    check("ollama", ollama_check)
    check("audio", audio_check)
    check("wake models", wake_model_check)
    check("session", session_check)
    run_tool_checks()

    width = max(len(n) for _, n, _ in results)
    failures = 0
    for status, name, detail in results:
        if status == FAIL:
            failures += 1
        print(f"[{status}] {name.ljust(width)}  {detail}")
    print(f"\n{len(results)} checks, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
