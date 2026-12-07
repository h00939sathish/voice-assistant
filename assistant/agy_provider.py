"""
Antigravity (agy) ACP provider — Buddy's optional hybrid cloud brain.

``agy acp`` is a long-lived Agent Client Protocol server over stdio.  A single
background thread owns the ACP connection and its asyncio loop, so the provider
can be called from Buddy's assistant loop and from the dashboard/API threads
without tying the subprocess to one event loop.

Only answer-only turns are routed here.  Antigravity has its own tools and its
own workspace; Buddy's desktop tools stay on the local path.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import shutil
import threading
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from assistant.personality import PersonalityEngine
from config import (
    AGY_AGENT,
    AGY_AGENT_DIR,
    AGY_BIN,
    AGY_ENABLED,
    AGY_INSTALL_AGENT,
    AGY_MODE,
    AGY_OFFLINE_COOLDOWN,
    AGY_THOUGHT_LEVEL,
    AGY_TIMEOUT,
    AGY_WORKSPACE,
)

try:
    from acp import PROTOCOL_VERSION, spawn_agent_process
    from acp.interfaces import Client
    from acp.schema import TextContentBlock

    ACP_AVAILABLE = True
    ACP_IMPORT_ERROR = ""
except Exception as exc:  # pragma: no cover - depends on optional package
    ACP_AVAILABLE = False
    ACP_IMPORT_ERROR = str(exc)
    Client = object  # type: ignore[assignment,misc]
    PROTOCOL_VERSION = 1
    spawn_agent_process = None
    TextContentBlock = None


_AGENT_EXTRA = """

# Voice interface mode

You are answering through Buddy's voice interface, not a coding session.
- Output ONLY the final spoken answer. Never narrate your reasoning, plans,
  configuration, or the fact that you are following instructions.
- Do not use tools, read files, run commands, or browse. Answer from knowledge.
- Plain prose only: no Markdown, lists, code fences, URLs, or emoji.
- One to three short sentences. If you do not know, say so in character.
- Never mention Antigravity, Gemini, Google, or that you are a language model.
"""


def _agent_path() -> Path:
    return Path(AGY_AGENT_DIR).expanduser() / AGY_AGENT / "agent.md"


def ensure_agent_definition() -> Path | None:
    """Write Buddy's Antigravity agent definition when it is missing or stale."""
    if not AGY_INSTALL_AGENT:
        return _agent_path()

    try:
        persona = PersonalityEngine().system_prompt("").strip()
    except Exception as exc:  # pragma: no cover - defensive
        print(f"   [!] Could not build Antigravity persona: {exc}")
        return None

    body = persona + _AGENT_EXTRA
    content = (
        "---\n"
        f"name: {AGY_AGENT}\n"
        "description: Buddy voice assistant persona for short spoken answers. "
        "No tools, no reasoning narration.\n"
        "tools: []\n"
        "mainAgent: true\n"
        "subagent: false\n"
        "model: flash\n"
        "commandExecutionPolicy: off\n"
        "---\n\n"
        f"{body}\n"
    )

    path = _agent_path()
    try:
        if not path.exists() or path.read_text(encoding="utf-8") != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            print(f"   🧠 Installed Antigravity agent definition at {path}")
    except OSError as exc:
        print(f"   [!] Could not install Antigravity agent definition: {exc}")
        return None
    return path


class _Collector(Client):
    """Minimal ACP client: collect spoken chunks, deny every tool request."""

    def __init__(self) -> None:
        self.chunks: list[str] = []
        self.last_usage: dict[str, Any] = {}

    async def request_permission(self, session_id, tool_call, options, **kwargs):
        print("   [!] Antigravity asked for a tool; denied (Buddy tools stay local)")
        return {"outcome": {"outcome": "cancelled"}}

    async def session_update(self, session_id, update, **kwargs):
        kind = type(update).__name__
        if kind == "AgentMessageChunk":
            text = getattr(getattr(update, "content", None), "text", None)
            if text:
                self.chunks.append(text)
        elif kind == "UsageUpdate":
            self.last_usage = {
                "used": getattr(update, "used", None),
                "size": getattr(update, "size", None),
                "cost": getattr(update, "cost", None),
            }


class _ThreadedAgyClient:
    """Own the ACP subprocess on a dedicated asyncio loop and thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run, name="buddy-agy-acp", daemon=True
        )
        self._ready = threading.Event()
        self._stack: AsyncExitStack | None = None
        self._conn = None
        self._session_id: str | None = None
        self._collector: _Collector | None = None
        self.last_usage: dict[str, Any] = {}
        self._thread.start()
        self._ready.wait(timeout=5)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._lock = asyncio.Lock()
        self._ready.set()
        self._loop.run_forever()

    def submit(
        self, text: str, history: list[dict[str, str]], context: str
    ) -> concurrent.futures.Future:
        return asyncio.run_coroutine_threadsafe(
            self._ask(text, history, context), self._loop
        )

    async def _ask(
        self, text: str, history: list[dict[str, str]], context: str
    ) -> str:
        async with self._lock:
            try:
                return await asyncio.wait_for(
                    self._prompt(text, history, context), timeout=AGY_TIMEOUT
                )
            except (asyncio.CancelledError, Exception):
                with contextlib.suppress(Exception):
                    await asyncio.shield(self._reset())
                raise

    async def _prompt(
        self, text: str, history: list[dict[str, str]], context: str
    ) -> str:
        fresh = await self._ensure_session()
        prompt = _format_prompt(text, context, history if fresh else None)

        if self._collector is None or self._conn is None or self._session_id is None:
            raise RuntimeError("Antigravity session is not ready")
        self._collector.chunks.clear()
        result = await self._conn.prompt(
            self._session_id,
            [TextContentBlock(type="text", text=prompt)],
        )
        answer = "".join(self._collector.chunks).strip()
        self.last_usage = dict(self._collector.last_usage)
        if not answer:
            raise RuntimeError(
                f"Antigravity returned no text (stop={getattr(result, 'stop_reason', '?')})"
            )
        return answer

    async def _ensure_session(self) -> bool:
        if self._session_id is not None:
            return False

        ensure_agent_definition()
        Path(AGY_WORKSPACE).expanduser().mkdir(parents=True, exist_ok=True)

        stack = AsyncExitStack()
        collector = _Collector()
        try:
            conn, _proc = await stack.enter_async_context(
                spawn_agent_process(
                    collector,
                    AGY_BIN,
                    "acp",
                    "--agent",
                    AGY_AGENT,
                    cwd=str(Path(AGY_WORKSPACE).expanduser()),
                )
            )
            await conn.initialize(PROTOCOL_VERSION)
            session = await conn.new_session(
                cwd=str(Path(AGY_WORKSPACE).expanduser())
            )
            if AGY_THOUGHT_LEVEL:
                with contextlib.suppress(Exception):
                    await conn.set_config_option(
                        "thought_level", session.session_id, AGY_THOUGHT_LEVEL
                    )

            self._stack = stack
            self._conn = conn
            self._collector = collector
            self._session_id = session.session_id
            print(
                "   🛰️ Antigravity session ready "
                f"({AGY_AGENT}, thinking={AGY_THOUGHT_LEVEL or 'default'})"
            )
            return True
        except Exception:
            with contextlib.suppress(Exception):
                await stack.aclose()
            raise

    async def _reset(self) -> None:
        stack, self._stack = self._stack, None
        self._conn = None
        self._collector = None
        self._session_id = None
        if stack is not None:
            with contextlib.suppress(Exception):
                await stack.aclose()

    async def warmup(self) -> None:
        async with self._lock:
            await self._ensure_session()

    def close(self) -> None:
        if not self._loop.is_running():
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
            future.result(timeout=5)
        except Exception:
            pass
        with contextlib.suppress(Exception):
            self._loop.call_soon_threadsafe(self._loop.stop)

    async def _shutdown(self) -> None:
        async with self._lock:
            await self._reset()


def _format_prompt(
    text: str,
    context: str,
    history: list[dict[str, str]] | None,
) -> str:
    """Build the first-turn prompt; later turns rely on the ACP session memory."""
    parts: list[str] = []
    if context.strip():
        parts.append(f"Background facts about the user:\n{context.strip()}")
    if history:
        lines = ["Recent conversation:"]
        for message in history[-6:]:
            role = str(message.get("role", ""))
            content = str(message.get("content", "")).strip()
            if role in {"user", "assistant"} and content:
                lines.append(f"{role.title()}: {content[:400]}")
        if len(lines) > 1:
            parts.append("\n".join(lines))
    parts.append(f"User: {text}")
    return "\n\n".join(parts)


class AgyProvider:
    """Availability + lifecycle wrapper around the threaded ACP client."""

    def __init__(self) -> None:
        self._client: _ThreadedAgyClient | None = None
        self._client_lock = threading.Lock()
        self._unavailable_until = 0.0
        self._last_error = ""
        self.last_usage: dict[str, Any] = {}

    @property
    def mode(self) -> str:
        return AGY_MODE

    @property
    def available(self) -> bool:
        if not AGY_ENABLED or AGY_MODE == "off":
            return False
        if not ACP_AVAILABLE:
            return False
        if time.monotonic() < self._unavailable_until:
            return False
        return shutil.which(AGY_BIN) is not None

    @property
    def unavailable_reason(self) -> str:
        if not AGY_ENABLED or AGY_MODE == "off":
            return "disabled"
        if not ACP_AVAILABLE:
            return f"agent-client-protocol missing ({ACP_IMPORT_ERROR})"
        if time.monotonic() < self._unavailable_until:
            return self._last_error or "temporarily unavailable"
        if shutil.which(AGY_BIN) is None:
            return f"{AGY_BIN} not found"
        return ""

    def mark_unavailable(self, reason: str, cooldown: int | None = None) -> None:
        seconds = AGY_OFFLINE_COOLDOWN if cooldown is None else cooldown
        self._unavailable_until = time.monotonic() + max(1, seconds)
        self._last_error = reason
        print(f"   [!] Antigravity paused for {seconds}s: {reason}")

    def _get_client(self) -> _ThreadedAgyClient:
        with self._client_lock:
            if self._client is None:
                self._client = _ThreadedAgyClient()
            return self._client

    async def warmup(self) -> bool:
        """Create the ACP session ahead of the first complex question."""
        if not self.available:
            return False
        try:
            client = self._get_client()
            future = asyncio.run_coroutine_threadsafe(client.warmup(), client._loop)
            await asyncio.wrap_future(future)
            return True
        except Exception as exc:
            self.mark_unavailable(str(exc), cooldown=120)
            return False

    async def ask(
        self,
        text: str,
        history: list[dict[str, str]] | None = None,
        context: str = "",
    ) -> str | None:
        if not self.available:
            return None
        client = self._get_client()
        future: concurrent.futures.Future | None = None
        try:
            future = client.submit(text, history or [], context)
            answer = await asyncio.wait_for(
                asyncio.wrap_future(future), timeout=AGY_TIMEOUT + 10
            )
            self.last_usage = dict(client.last_usage)
            return answer
        except TimeoutError:
            if future is not None:
                future.cancel()
            self.mark_unavailable("prompt timed out", cooldown=60)
            return None
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            print(f"   [!] Antigravity failed: {message}")
            lowered = message.lower()
            if any(
                token in lowered
                for token in ("auth", "sign in", "login", "credential", "unauthorized")
            ):
                self.mark_unavailable("not signed in", cooldown=AGY_OFFLINE_COOLDOWN)
            else:
                self.mark_unavailable(message, cooldown=120)
            return None

    def close(self) -> None:
        with self._client_lock:
            client, self._client = self._client, None
        if client is not None:
            client.close()
