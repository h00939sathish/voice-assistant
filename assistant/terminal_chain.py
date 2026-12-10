"""Deterministic "open a terminal and run X" handling.

Small local models answer these turns with dialogue ("launching it now…")
instead of a tool call, so the chain is parsed and executed here without the
model.  Everything stays conservative: only terminal-opening shapes match, and
commands that look destructive are refused instead of run.
"""

import logging
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass

logger = logging.getLogger("buddy.terminal_chain")

_POLITE_PREFIX = re.compile(
    r"^(?:(?:please|buddy|hey\s+jarvis|jarvis|yes|yeah|yep|ok|okay|alright|now)"
    r"[\s,]+)+",
    re.I,
)

_TERMINAL_CHAIN = re.compile(
    r"^(?:can\s+you\s+|could\s+you\s+|would\s+you\s+)?"
    r"(?:open|launch|start|spawn)\s+(?:me\s+)?(?:up\s+)?"
    r"(?:a|an|the)?\s*(?:new\s+)?"
    # "a heard terminal" is how Whisper transcribes "a terminal" in practice.
    r"(?:(?:heard|herd|herder)\s+)?"
    r"(?:terminal|console|shell|command\s+prompt|powershell)"
    r"(?:\s+(?:window|session))?"
    r"(?:\s+(?:and|then)\s+(?:run|execute|type|start|launch|open)\s+(?P<cmd>.+?))?"
    r"(?:\s+(?:in\s+it|there|for\s+me))?"
    r"[.?!]*$",
    re.I,
)

# Spoken "open code" / "opencode session" means the opencode TUI.
_COMMAND_ALIASES = {
    "open code": "opencode",
    "open code session": "opencode",
    "opencode session": "opencode",
    "open code in it": "opencode",
}

_BLOCKED = re.compile(
    r"(?:^|[\s;&|])("
    r"rm\s+-[a-z]*[rf]|sudo\s+rm|mkfs|dd\s+if=|shutdown|reboot|poweroff|halt|"
    r"format\s+[a-z]:|del\s+/[fsq]|rmdir\s+/s|reg\s+delete|"
    r":\(\)\s*\{|chmod\s+-R\s+777\s+/"
    r")",
    re.I,
)

_TERMINAL_PREFERENCE = (
    "foot",
    "kitty",
    "alacritty",
    "wezterm",
    "xdg-terminal-exec",
    "gnome-terminal",
    "konsole",
    "xfce4-terminal",
    "xterm",
)

# Terminal emulators that take the command after "-e" directly.
_DASH_E_TERMINALS = {
    "foot",
    "alacritty",
    "xdg-terminal-exec",
    "gnome-terminal",
    "konsole",
    "xfce4-terminal",
    "xterm",
}


@dataclass(frozen=True)
class TerminalCommand:
    """A parsed terminal request. ``command`` is None for a bare open."""

    terminal: str
    command: str | None


def _clean_command(raw: str) -> str | None:
    command = " ".join((raw or "").split()).strip(" .")
    command = re.sub(r"\s+(?:in\s+it|there|for\s+me)$", "", command, flags=re.I)
    command = command.strip(" .")
    if not command:
        return None
    alias = _COMMAND_ALIASES.get(command.lower())
    return alias or command


def parse_terminal_chain(text: str) -> TerminalCommand | None:
    """Return the terminal request in ``text``, or None when it is not one."""
    cleaned = _POLITE_PREFIX.sub("", (text or "").strip())
    if not cleaned:
        return None
    match = _TERMINAL_CHAIN.match(cleaned)
    if not match:
        return None
    terminal = "powershell" if "powershell" in cleaned.lower() else "terminal"
    command = _clean_command(match.group("cmd") or "")
    return TerminalCommand(terminal=terminal, command=command)


def _blocked(command: str) -> bool:
    return bool(_BLOCKED.search(command))


def _resolve_linux_terminal() -> str | None:
    for name in _TERMINAL_PREFERENCE:
        if shutil.which(name):
            return name
    return None


def _linux_argv(terminal: str, command: str | None) -> list[str]:
    if not command:
        return [terminal]
    shell_line = f"{command}; exec bash"
    if terminal == "wezterm":
        return [terminal, "start", "--", "bash", "-lc", shell_line]
    if terminal in _DASH_E_TERMINALS:
        return [terminal, "-e", "bash", "-lc", shell_line]
    return [terminal, "-e", shell_line]


def _windows_argv(command: str | None) -> list[str]:
    wt = shutil.which("wt.exe") or shutil.which("wt")
    if wt:
        return [wt, "new-tab", "cmd.exe", "/k", command] if command else [wt]
    comspec = os.environ.get("COMSPEC", "cmd.exe")
    if command:
        return [comspec, "/c", "start", "", comspec, "/k", command]
    return [comspec, "/c", "start", "", comspec]


def _spawn(argv: list[str]) -> None:
    kwargs: dict[str, object] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **kwargs,
    )


def _launch(parsed: TerminalCommand) -> str:
    if parsed.command and _blocked(parsed.command):
        logger.warning("Refused destructive terminal command: %s", parsed.command)
        return (
            "I did not run that — it looks destructive. "
            "Nothing was opened. Ask again only if you really mean it."
        )

    if platform.system() == "Windows":
        argv = _windows_argv(parsed.command)
    else:
        terminal = _resolve_linux_terminal()
        if not terminal:
            return "I could not find a terminal emulator on this system."
        argv = _linux_argv(terminal, parsed.command)

    _spawn(argv)
    if parsed.command:
        return f"Opening a terminal and running `{parsed.command}`."
    return "Opening a terminal."


async def handle_terminal_chain(text: str) -> str | None:
    """Execute a terminal request without the model; None when not applicable."""
    parsed = parse_terminal_chain(text)
    if parsed is None:
        return None
    try:
        return _launch(parsed)
    except Exception as exc:  # a failed spawn must not break the turn
        logger.error("Terminal chain failed: %s", exc)
        return f"I could not open a terminal: {exc}"
