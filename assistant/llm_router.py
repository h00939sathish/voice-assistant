"""
LLM Router - Handles local (Ollama) and online (Groq, Nvidia, OpenRouter, Gemini) models

This is the main interface module. Provider implementations and fallback logic
have been extracted to separate modules:
- llm_providers.py: Provider classes and client management
- llm_fallback.py: Fallback logic and provider priority
"""

import asyncio
import json
import os
import re
import time
from collections.abc import Callable
from typing import Any

from assistant.fact_extractor import FactExtractor
from assistant.interfaces import ILLMProvider
from assistant.llm_fallback import FallbackChain, FallbackConfig, determine_intent
from assistant.llm_providers import (
    ProviderRegistry,
    chat_freellmapi,
    chat_gemini,
    chat_groq,
    chat_lmstudio,
    chat_nvidia,
    chat_ollama,
    chat_opencode,
    chat_openrouter,
)
from assistant.personality import PersonalityEngine
from assistant.task_executor import TaskState, TaskStep
from assistant.tool_runner import ToolRunner, ToolStatus
from config import (
    AGY_MODE,
    AGY_TIMEOUT,
    DYNAMIC_TOOL_DISCOVERY_ENABLED,
    DYNAMIC_TOOL_DISCOVERY_TOP_K,
    LLM_PRIORITY_MODE,
)


def _timeout_from_env(name: str, default: float) -> float:
    """Read a positive timeout in seconds from the environment.

    Slow machines (Windows laptops with a partially offloaded model) need more
    than the default 12 s, but a bad value must never disable the guard.
    """
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


# Appended to every system prompt.  Small local models role-play actions
# ("launching it now…") instead of calling a tool, and the Antigravity path has
# no tools at all, so both need the same ground truth: there is no mode that
# removes tool access, and an action is only done when a tool result says so.
_TOOL_PROTOCOL = (
    "\n\nTOOL PROTOCOL:\n"
    "- No mode disables your tools. There is no 'voice mode', 'text-only mode' "
    "or similar restriction; never use one as a reason you cannot open apps, "
    "run commands, or use a tool.\n"
    "- When asked to open, launch, close, search, type, run, or change something, "
    "call the matching tool and wait for its result.\n"
    "- Never say an action succeeded, started, or is in progress unless a tool "
    "call actually ran. If no available tool can do it, say so plainly in one "
    "sentence instead of narrating the action.\n"
)


class LLMRouter(ILLMProvider):
    """Routes between multiple LLM providers with fallback logic"""

    _SKIP_MEMORY_PHRASES = {
        "time",
        "date",
        "weather",
        "play",
        "stop",
        "pause",
        "mute",
        "volume",
        "timer",
        "alarm",
        "lock",
        "sleep",
        "shutdown",
    }

    _NO_TOOL_PATTERNS = {
        "hello",
        "hi",
        "hey",
        "thanks",
        "thank you",
        "bye",
        "goodbye",
        "good morning",
        "good night",
        "how are you",
        "who are you",
        "what's your name",
        "what is your name",
        "tell me a joke",
        "what can you do",
        "help",
    }

    _ACTION_VERBS = {
        "search",
        "find",
        "open",
        "run",
        "execute",
        "send",
        "create",
        "delete",
        "write",
        "play",
        "set",
        "remind",
        "schedule",
        "download",
        "install",
        "check",
        "scan",
        "launch",
        "close",
    }

    _CONVERSATIONAL_STARTS = (
        "who ",
        "what ",
        "why ",
        "how ",
        "when ",
        "where ",
        "which ",
        "whose ",
        "explain ",
        "describe ",
        "define ",
        "compare ",
        "tell me ",
        "summarize ",
        "summarise ",
        "analyze ",
        "analyse ",
        "calculate ",
    )

    _CONVERSATIONAL_HINTS = (
        "difference between",
        "meaning of",
        "pros and cons",
        "in simple terms",
        "for a beginner",
    )

    # A question about the assistant's own failure to act is a complaint, not a
    # conceptual question.  Keep it on the tool path so the model sees its
    # tools and can actually fix the previous turn.
    _ACCOUNTABILITY_MARKERS = (
        "why are you not",
        "why aren't you",
        "why did you not",
        "why didn't you",
        "why won't you",
        "why can't you",
        "why couldn't you",
        "you didn't",
        "you did not",
        "you said you would",
        "nothing happened",
        "didn't work",
        "did not work",
        "not working",
    )

    # Live-data nouns belong to Buddy's local skills.  A conceptual question
    # containing one of these is still a tool turn, even if it starts with
    # "explain" or "compare".
    _AGY_EXCLUDED_TERMS = {
        "weather",
        "forecast",
        "temperature",
        "rain",
        "news",
        "headline",
        "email",
        "calendar",
        "spotify",
        "song",
        "music",
        "file",
        "folder",
        "screen",
        "screenshot",
        "volume",
        "battery",
        "cpu",
        "ram",
        "disk",
        "reminder",
        "timer",
        "alarm",
        "clipboard",
        "window",
        "app",
        "application",
        "time",
        "date",
        "youtube",
        "chrome",
        "brave",
        "browser",
        "tab",
        "website",
    }

    _CHAT_TIMEOUT = _timeout_from_env("LLM_CHAT_TIMEOUT", 12.0)
    _TOOL_TIMEOUT = _timeout_from_env("LLM_TOOL_TIMEOUT", 40.0)

    def __init__(
        self,
        conversation_memory=None,
        long_term_memory=None,
        prefer_local: bool = None,
        personality: PersonalityEngine | None = None,
    ):
        # Use config LLM_PRIORITY_MODE to determine default
        if prefer_local is None:
            prefer_local = LLM_PRIORITY_MODE != "online_only"
        self.prefer_local = prefer_local
        self.conversation_memory = conversation_memory
        self.long_term_memory = long_term_memory
        self.personality = personality or PersonalityEngine()

        self._provider_registry = ProviderRegistry()
        self._fallback_config = FallbackConfig(prefer_local)
        self._fallback_chain = FallbackChain(self._fallback_config)

        self._dynamic_tool_discovery = DYNAMIC_TOOL_DISCOVERY_ENABLED
        self._tool_discovery_top_k = max(1, DYNAMIC_TOOL_DISCOVERY_TOP_K)

        self.fact_extractor = (
            FactExtractor(
                self,
                conversation_memory=self.conversation_memory,
                long_term_memory=self.long_term_memory,
            )
            if self.long_term_memory
            else None
        )

        self._tool_runner = ToolRunner(status_callback=self._emit_status)
        self._task_executor = None
        self._last_batch_should_halt = False
        self._last_batch_halt_message = ""

        self._status_callback: Callable[[str], None] | None = None
        self._usage_stats: dict[str, Any] = {
            "requests_total": 0,
            "requests_by_provider": {},
            "last_provider": "",
            "last_model": "",
            "last_latency_ms": 0,
        }

        self._start_health_checks()

    def _start_health_checks(self):
        import threading

        threading.Thread(
            target=self._provider_registry.run_health_checks, daemon=True
        ).start()

    def get_provider_health(self) -> list[dict[str, Any]]:
        """Last provider health-check results: [{provider, ok, model}]."""
        return self._provider_registry.get_last_health_results()

    def set_routing_mode(self, prefer_local: bool) -> bool:
        """Switch between local-first and cloud-first routing."""
        self.prefer_local = bool(prefer_local)
        self._fallback_config.prefer_local = self.prefer_local
        return self.prefer_local

    def set_preferred_model(self, model: str, provider: str | None = None) -> dict[str, str]:
        """Update the active model / routing preference at runtime."""
        clean_model = (model or "").strip()
        if not clean_model:
            raise ValueError("Model name is required")
        prov = (provider or "").strip().lower()
        if prov in {"", "ollama"}:
            ollama_prov = getattr(self._provider_registry, "ollama", None)
            if ollama_prov is not None:
                ollama_prov.model_name = clean_model
            self.set_routing_mode(True)
            return {"model": clean_model, "provider": "ollama"}
        if prov in {"groq", "gemini", "nvidia", "openrouter", "opencode", "freellmapi", "agy"}:
            self.set_routing_mode(False)
            return {"model": clean_model, "provider": prov}
        raise ValueError(f"Unknown provider: {provider}")

    def _model_name_for_provider(self, provider_name: str) -> str:
        key = provider_name.lower().replace(" ", "")
        prov = getattr(self._provider_registry, key, None)
        if key == "ollama" and prov is not None:
            return str(getattr(prov, "model_name", "") or "")
        if key == "agy":
            return "agy-acp"
        for row in self.get_provider_health() or []:
            if str(row.get("provider", "")).lower().replace(" ", "") == key:
                return str(row.get("model", "") or "")
        return ""

    def _record_usage(self, provider_name: str, latency_ms: int) -> None:
        self._usage_stats["requests_total"] += 1
        by_prov = self._usage_stats["requests_by_provider"]
        by_prov[provider_name] = int(by_prov.get(provider_name, 0)) + 1
        self._usage_stats["last_provider"] = provider_name
        self._usage_stats["last_model"] = self._model_name_for_provider(provider_name)
        self._usage_stats["last_latency_ms"] = max(0, int(latency_ms))

    def get_usage_summary(self) -> dict[str, Any]:
        """Return live routing, active model, and provider request statistics."""
        ollama_prov = getattr(self._provider_registry, "ollama", None)
        agy_prov = getattr(self._provider_registry, "agy", None)
        agy_usage = dict(getattr(agy_prov, "last_usage", {}) or {}) if agy_prov else {}
        return {
            "prefer_local": bool(self.prefer_local),
            "active_model": str(getattr(ollama_prov, "model_name", "") or "") if ollama_prov else "",
            "requests_total": int(self._usage_stats["requests_total"]),
            "requests_by_provider": dict(self._usage_stats["requests_by_provider"]),
            "last_provider": self._usage_stats["last_provider"],
            "last_model": self._usage_stats["last_model"],
            "last_latency_ms": self._usage_stats["last_latency_ms"],
            "agy": {
                "mode": AGY_MODE,
                "available": bool(getattr(agy_prov, "available", False)) if agy_prov else False,
                "unavailable_reason": str(getattr(agy_prov, "unavailable_reason", "")) if agy_prov else "unavailable",
                "last_usage": agy_usage,
            },
            "providers": self.get_provider_health(),
        }

    def register_status_callback(self, callback: Callable[[str], None]):
        self._status_callback = callback

    def set_task_executor(self, executor) -> None:
        self._task_executor = executor

    def get_tool_runner(self) -> ToolRunner:
        return self._tool_runner

    def _emit_status(self, status: str):
        if self._status_callback:
            try:
                self._status_callback(status)
            except Exception as e:
                print(f"Error in status callback: {e}")

    async def _execute_tool_batch(
        self,
        tool_calls: list[dict[str, Any]],
        user_message: str,
    ) -> list[str]:
        self._last_batch_should_halt = False
        self._last_batch_halt_message = ""
        if not tool_calls:
            return []

        if len(tool_calls) == 1 or self._task_executor is None:
            results = []
            for tool_call in tool_calls:
                tr = await self._tool_runner.execute(
                    tool_call["name"],
                    tool_call["args"],
                    user_intent=user_message,
                )
                results.append(tr.to_content_str())
                if tr.status in {
                    ToolStatus.REQUIRES_CONFIRMATION,
                    ToolStatus.BLOCKED,
                    ToolStatus.CLARIFICATION_NEEDED,
                }:
                    self._last_batch_should_halt = True
                    self._last_batch_halt_message = tr.to_content_str()
                    break
            return results

        task = self._task_executor.create_task(
            goal=user_message,
            steps=[
                TaskStep(
                    tool_name=tool_call["name"],
                    args=tool_call["args"],
                    description=f"Execute {tool_call['name']}",
                )
                for tool_call in tool_calls
            ],
        )
        task = await self._task_executor.run(task.id)

        results: list[str] = []
        for tool_call, step in zip(tool_calls, task.steps, strict=False):
            if step.status == "done":
                results.append(step.result or f"{tool_call['name']} completed.")
            elif step.result_status in {
                ToolStatus.REQUIRES_CONFIRMATION.value,
                ToolStatus.BLOCKED.value,
                ToolStatus.CLARIFICATION_NEEDED.value,
            }:
                halt_message = (
                    step.result
                    or step.error
                    or f"{tool_call['name']} did not complete."
                )
                self._last_batch_should_halt = True
                self._last_batch_halt_message = halt_message
                results.append(halt_message)
                break
            elif step.error:
                results.append(f"Error executing {tool_call['name']}: {step.error}")
            else:
                results.append(f"{tool_call['name']} did not complete.")
        return results

    def _emit_subsystem_health(
        self, subsystem: str, state: str, detail: str = ""
    ) -> None:
        try:
            from assistant.events import SubsystemStateEvent, bus

            bus.publish(
                SubsystemStateEvent(subsystem=subsystem, state=state, detail=detail)
            )
        except Exception:
            pass

    def _should_skip_memory(self, user_message: str) -> bool:
        lower = user_message.lower()
        return any(kw in lower for kw in self._SKIP_MEMORY_PHRASES)

    def _build_messages(
        self, user_message: str, history: list[dict[str, str]]
    ) -> list[dict[str, str]]:
        memory_prompt = self._memory_context(user_message)
        system_prompt = self.personality.system_prompt(memory_prompt) + _TOOL_PROTOCOL
        messages = [{"role": "system", "content": system_prompt}]

        if history:
            # Some chat templates (Qwen) only allow one system message at index
            # 0. Older fact extraction wrote facts into history as system
            # turns, so drop any that are still persisted.
            messages.extend(
                msg for msg in history if msg.get("role") != "system"
            )

        messages.append({"role": "user", "content": user_message})
        return messages

    def _memory_context(self, user_message: str) -> str:
        """Long-term facts formatted for either Qwen or Antigravity."""
        memory_prompt = ""
        if self.long_term_memory and not self._should_skip_memory(user_message):
            try:
                facts = self.long_term_memory.get_facts_for_prompt(query=user_message)
                if facts:
                    memory_prompt += "\n\nKNOWN FACTS:\n" + facts

                relationships = self.long_term_memory.get_relationship_context(
                    user_message
                )
                if relationships:
                    memory_prompt += "\n\nKNOWN RELATIONSHIPS:\n" + relationships
            except Exception:
                pass
        return memory_prompt

    @staticmethod
    def _should_lead_with_agy(intent: str) -> bool:
        """Complex answer-only turns go to Antigravity first; local is fallback."""
        if AGY_MODE == "always":
            return True
        return AGY_MODE == "complex" and intent == "complex"

    @classmethod
    def _has_action_verb(cls, words: set[str]) -> bool:
        """True when the turn contains an action verb in any inflection.

        ``_ACTION_VERBS`` holds base forms, but people say "opening",
        "launched", "runs".  A plain set intersection missed those and let an
        action request fall through to the answer-only Antigravity path, which
        has no tools and then invents an excuse for not acting.
        """
        verbs = cls._ACTION_VERBS
        for word in words:
            if word in verbs:
                return True
            for suffix, limit in (("ing", 4), ("ed", 3), ("s", 2)):
                if not word.endswith(suffix) or len(word) <= limit:
                    continue
                stem = word[: -len(suffix)]
                if stem in verbs:
                    return True
                # "opening" -> "open" (drop the doubled consonant of "running")
                if stem + "e" in verbs:
                    return True
                if len(stem) > 2 and stem[-1] == stem[-2] and stem[:-1] in verbs:
                    return True
        return False

    def _agy_eligible(self, user_message: str, action: str) -> bool:
        """Whether an answer-only turn can be handed to Antigravity.

        ``_decide_action`` labels most sentences longer than four words as
        ``single_tool`` because the local model may need tool discovery.  A
        conversational question without an action verb or a matched skill is
        still answer-only, so it is safe to route to Antigravity.
        """
        if action == "answer_direct":
            return True
        if action not in {"single_tool", "multi_step"}:
            return False

        lower = user_message.lower().strip()
        words = set(re.findall(r"[a-z']+", lower))
        if self._has_action_verb(words):
            return False
        if words & self._AGY_EXCLUDED_TERMS:
            return False
        if any(marker in lower for marker in self._ACCOUNTABILITY_MARKERS):
            return False

        try:
            from assistant.skills_registry import SkillsRegistry

            matched = SkillsRegistry.match_skill(user_message)
            if matched and getattr(matched, "name", "") != "mcp":
                return False
        except Exception:
            pass

        if lower.endswith("?"):
            return True
        if lower.startswith(self._CONVERSATIONAL_STARTS):
            return True
        return any(hint in lower for hint in self._CONVERSATIONAL_HINTS)

    @staticmethod
    def _tool_name_from_schema(schema: dict[str, Any]) -> str:
        return schema.get("function", {}).get("name", "")

    @staticmethod
    def _compact_tool(schema: dict[str, Any]) -> dict[str, str]:
        fn = schema.get("function", {})
        return {
            "name": fn.get("name", ""),
            "description": fn.get("description", ""),
        }

    def _build_search_tools_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": "search_tools",
                "description": (
                    "Find the most relevant tools for the user's request. "
                    "Call this before using any other tool."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Natural-language task to find tools for.",
                        },
                        "top_k": {
                            "type": "integer",
                            "description": "Maximum number of tools to return.",
                            "minimum": 1,
                            "maximum": 20,
                        },
                    },
                    "required": ["query"],
                },
            },
        }

    def _initial_toolset(self, all_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not all_tools:
            return []
        if not self._dynamic_tool_discovery:
            return all_tools
        return [self._build_search_tools_schema()]

    @staticmethod
    def _merge_tool_schemas(
        base: list[dict[str, Any]], extra: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for tool in (base or []) + (extra or []):
            name = tool.get("function", {}).get("name", "")
            if not name or name in seen:
                continue
            merged.append(tool)
            seen.add(name)
        return merged

    @staticmethod
    def _parse_tool_args(raw_args: Any) -> dict[str, Any]:
        if isinstance(raw_args, dict):
            return raw_args
        if isinstance(raw_args, str):
            text = raw_args.strip()
            if not text:
                return {}
            try:
                parsed = json.loads(text)
                return parsed if isinstance(parsed, dict) else {"query": text}
            except json.JSONDecodeError:
                return {"query": text}
        return {}

    def _fallback_tool_discovery(
        self, query: str, all_tools: list[dict[str, Any]], top_k: int
    ) -> list[dict[str, Any]]:
        tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))
        scored = []
        for schema in all_tools:
            fn = schema.get("function", {})
            name = fn.get("name", "").lower()
            desc = (fn.get("description") or "").lower()
            haystack = f"{name} {desc}"
            score = sum(1 for token in tokens if token in haystack)
            if score > 0:
                scored.append((score, name, schema))

        scored.sort(key=lambda item: (-item[0], item[1]))
        if scored:
            return [item[2] for item in scored[:top_k]]

        return all_tools[: min(top_k, 3)]

    @staticmethod
    def _normalize_model_tool_call(
        fn_name: str, args: dict[str, Any], user_message: str
    ) -> tuple[str, dict[str, Any]]:
        normalized_name = fn_name
        normalized_args = dict(args or {})

        if fn_name != "browser":
            return normalized_name, normalized_args

        command = str(normalized_args.get("command") or user_message or "").strip()
        lower = command.lower()

        if "youtube" in lower and ("play" in lower or "song" in lower or "search" in lower):
            from skills.browser_skill import BrowserSkill

            yt = BrowserSkill._normalize_command(command)
            if yt.get("tool_name") == "browser_play_youtube":
                return "browser_play_youtube", {"query": yt["query"]}

        if "search for " in lower:
            query = command[lower.index("search for ") + len("search for ") :].strip(
                " ."
            )
            if query:
                return "browser_search", {"query": query}

        if lower.startswith("search "):
            query = command[len("search ") :].strip(" .")
            if query:
                return "browser_search", {"query": query}

        if lower.startswith("open "):
            target = command[len("open ") :].strip()
            if " and search for " in lower:
                query = command[
                    lower.index(" and search for ") + len(" and search for ") :
                ].strip(" .")
                if query:
                    return "browser_search", {"query": query}
            if target:
                if any(
                    token in target for token in (".", "http://", "https://", "www.")
                ):
                    return "browser_navigate", {"url": target}
                return "browser_search", {"query": target}

        return normalized_name, normalized_args

    async def _discover_tools(
        self, query: str, all_tools: list[dict[str, Any]], top_k: int
    ) -> list[dict[str, Any]]:
        if not all_tools:
            return []

        top_k = min(max(1, top_k), 20)
        name_to_schema = {
            self._tool_name_from_schema(schema): schema for schema in all_tools
        }

        try:
            from assistant.skills_registry import registry

            mcp_instance = registry.create_instance("mcp")
            if mcp_instance and hasattr(mcp_instance, "handle_tool_call"):
                router_result = await mcp_instance.handle_tool_call(
                    {
                        "_mcp_server": "router",
                        "_mcp_tool": "get_tools_for_query",
                        "query": query,
                        "top_k": top_k,
                    },
                    context={},
                )
                data = json.loads(router_result)
                names = [tool.get("name", "") for tool in data.get("tools", [])]
                expanded: list[str] = []
                alias_map = {
                    "browser": [
                        "browser_play_youtube",
                        "browser_search",
                        "browser_navigate",
                        "browser_list_tabs",
                        "browser_extract_text",
                    ],
                    "youtube_music": ["browser_play_youtube"],
                }
                for raw_name in names:
                    if raw_name in name_to_schema and raw_name not in expanded:
                        expanded.append(raw_name)
                    for mapped in alias_map.get(raw_name, ()):
                        if mapped in name_to_schema and mapped not in expanded:
                            expanded.append(mapped)
                discovered = [name_to_schema[name] for name in expanded]
                if discovered:
                    print(
                        f"   🔍 search_tools: router returned {len(discovered)} tools"
                    )
                    return discovered[:top_k]
        except Exception as e:
            print(f"   [!] search_tools router fallback: {e}")

        discovered = self._fallback_tool_discovery(query, all_tools, top_k)
        print(f"   🔍 search_tools: lexical fallback returned {len(discovered)} tools")
        return discovered

    async def _get_all_tools_async(
        self, query: str = "", prefilter: bool = True
    ) -> list[dict]:
        from assistant.skills_registry import registry

        tools = registry.get_tool_definitions()

        try:
            mcp_instance = registry.create_instance("mcp")
            if mcp_instance and hasattr(mcp_instance, "get_mcp_tools"):
                mcp_tools = await asyncio.wait_for(
                    mcp_instance.get_mcp_tools(), timeout=5.0
                )
                if mcp_tools:
                    tools.extend(mcp_tools)
                    self._emit_subsystem_health(
                        "mcp", "healthy", f"{len(mcp_tools)} tools loaded"
                    )
                else:
                    self._emit_subsystem_health("mcp", "degraded", "no tools loaded")
        except TimeoutError:
            print("   [!] MCP dynamic tool discovery timed out after 5.0 seconds.")
            self._emit_subsystem_health("mcp", "degraded", "discovery timeout")
        except Exception as e:
            print(f"   [!] Failed to pull dynamic MCP tools: {e}")
            self._emit_subsystem_health("mcp", "degraded", str(e))

        if prefilter and query and tools:
            try:
                mcp_instance = registry.create_instance("mcp")
                if mcp_instance and hasattr(mcp_instance, "handle_tool_call"):
                    router_result = await mcp_instance.handle_tool_call(
                        {
                            "_mcp_server": "router",
                            "_mcp_tool": "get_tools_for_query",
                            "query": query,
                            "top_k": 12,
                        },
                        context={},
                    )
                    data = json.loads(router_result)
                    relevant_names = {t["name"] for t in data.get("tools", [])}
                    if relevant_names:
                        filtered = [
                            t
                            for t in tools
                            if t.get("function", {}).get("name", "") in relevant_names
                        ]
                        if filtered:
                            print(
                                f"   🔀 Router: {len(tools)} → {len(filtered)} tools for query"
                            )
                            return filtered
            except Exception as e:
                print(f"   [!] Tool Router unavailable, using full list: {e}")

        return tools

    async def _decide_action(self, text: str) -> str:
        lower = text.lower().strip()
        words = lower.split()

        if lower in self._NO_TOOL_PATTERNS:
            return "answer_direct"

        if len(words) <= 4 and not any(w in self._ACTION_VERBS for w in words):
            return "answer_direct"

        compound_markers = {"and then", "after that", "and also", "first do", "then do"}
        if any(m in lower for m in compound_markers):
            return "multi_step"

        action_count = sum(1 for w in words if w in self._ACTION_VERBS)
        if action_count >= 2:
            return "multi_step"

        try:
            from assistant.skills_registry import SkillsRegistry

            matched_skill = SkillsRegistry.match_skill(text)
            if matched_skill and getattr(matched_skill, "name", "") != "mcp":
                return "single_tool"
        except Exception:
            pass

        return "single_tool"

    async def _classify_intent(self, text: str) -> str:
        return determine_intent(text)

    async def _handle_task_control_message(self, user_message: str) -> str | None:
        if not self._task_executor:
            return None

        lower = user_message.lower().strip()
        if not lower:
            return None

        if (
            lower in {"task status", "status of task", "active task"}
            or "what are you working on" in lower
        ):
            return self._task_executor.get_task_summary()

        if lower in {"list tasks", "show tasks"}:
            tasks = sorted(
                self._task_executor.get_all_tasks(),
                key=lambda t: t.updated_at,
                reverse=True,
            )[:5]
            if not tasks:
                return "No tasks found."
            lines = ["Recent tasks:"]
            for task in tasks:
                lines.append(f"- {task.id} [{task.state.value}] {task.goal}")
            return "\n".join(lines)

        if lower.startswith("pause task") or lower in {
            "pause that",
            "pause it",
            "pause current task",
        }:
            task_id = None
            match = re.search(r"pause task\s+([a-z0-9-]+)$", lower)
            if match:
                task_id = match.group(1)

            target = (
                self._task_executor.get_task(task_id)
                if task_id
                else self._task_executor.get_active_task()
            )
            if not target or target.state != TaskState.RUNNING:
                return "No running task is available to pause."

            self._task_executor.pause(target.id)
            return f"Pause requested for task {target.id}."

        if lower.startswith("resume task") or lower in {
            "resume that",
            "resume it",
            "resume last task",
        }:
            task_id = None
            match = re.search(r"resume task\s+([a-z0-9-]+)$", lower)
            if match:
                task_id = match.group(1)

            target = (
                self._task_executor.get_task(task_id)
                if task_id
                else self._task_executor.get_latest_paused_task()
            )
            if not target:
                return "No paused task is available to resume."
            if target.state != TaskState.PAUSED:
                return f"Task {target.id} is not paused (state={target.state.value})."

            async def _resume_in_background(resume_task_id: str):
                try:
                    await self._task_executor.resume(resume_task_id)
                except Exception as e:
                    self._emit_status(f"Task {resume_task_id} resume failed: {e}")

            asyncio.create_task(_resume_in_background(target.id))
            return f"Resuming task {target.id} in the background."

        return None

    async def _call_provider(
        self, name: str, method, user_message: str, history, tools=None
    ):
        has_tools = bool(tools)
        if name == "Gemini":
            coro = method(
                self._provider_registry.gemini,
                self._build_messages,
                user_message,
                history,
            )
        else:
            coro = method(
                getattr(self._provider_registry, name.lower().replace(" ", "")),
                self._build_messages,
                user_message,
                history,
                tools,
                self._tool_discovery_top_k,
                self._execute_tool_batch,
                self._discover_tools,
                self._initial_toolset,
                self._merge_tool_schemas,
                self._parse_tool_args,
                self._normalize_model_tool_call,
                self._compact_tool,
                self._tool_name_from_schema,
            )
        return await self._provider_registry.with_timeout(
            coro,
            name,
            has_tools,
            AGY_TIMEOUT if name == "Agy" else self._CHAT_TIMEOUT,
            self._TOOL_TIMEOUT,
        )

    async def chat(
        self, user_message: str, history: list[dict[str, str]] | None = None
    ) -> str:
        response = None
        self._fallback_chain.reset()

        task_control_response = await self._handle_task_control_message(user_message)
        if task_control_response is not None:
            return task_control_response

        action = await self._decide_action(user_message)
        print(f"   🎯 Decision: {action.upper()}")

        intent = await self._classify_intent(user_message)
        print(f"   🧠 Semantic Intent: {intent.upper()}")

        agy = getattr(self._provider_registry, "agy", None)
        agy_available = getattr(agy, "available", False) is True
        agy_leads = (
            action != "answer_direct"
            and agy_available
            and self._agy_eligible(user_message, action)
            and self._should_lead_with_agy(intent)
        )

        tools = []
        if action != "answer_direct" and not agy_leads:
            tools = await self._get_all_tools_async(
                query=user_message, prefilter=not self._dynamic_tool_discovery
            )

        providers = self._provider_registry.get_all_providers()
        base_providers = []
        for p in providers:
            pname = p["name"]
            if pname == "Ollama":
                available = p["provider"].available
                handler = self._chat_ollama
            elif pname == "LM Studio":
                available = p["provider"].available
                handler = self._chat_lmstudio
            elif pname == "Groq":
                available = p["provider"].client is not None
                handler = self._chat_groq
            elif pname == "Nvidia":
                available = p["provider"].client is not None
                handler = self._chat_nvidia
            elif pname == "Gemini":
                available = p["provider"].client is not None
                handler = self._chat_gemini
            elif pname == "OpenRouter":
                available = p["provider"].client is not None
                handler = self._chat_openrouter
            elif pname == "OpenCode":
                available = p["provider"].client is not None
                handler = self._chat_opencode
            elif pname == "FreeLLMAPI":
                available = p["provider"].client is not None
                handler = self._chat_freellmapi
            elif pname == "Agy":
                # Antigravity is an agent with its own tools; only use it for
                # answer-only turns so Buddy's local desktop tools remain in
                # charge of actions.
                if not self._agy_eligible(user_message, action):
                    continue
                available = p["provider"].available
                handler = self._chat_agy
            else:
                continue

            base_providers.append(
                {
                    "name": pname,
                    "handler": handler,
                    "available": available,
                    "latency_profile": p["latency"],
                    "reasoning_strength": p["reasoning"],
                    "local": p["local"],
                }
            )

        sorted_providers = self._fallback_config.sort_providers(base_providers, intent)

        # Hybrid mode: a complex answer-only question leads with Antigravity;
        # every other provider (including local Qwen) remains the fallback.
        if self._should_lead_with_agy(intent):
            agy_first = [
                item for item in sorted_providers if item[0] == "Agy" and item[2]
            ]
            if agy_first:
                sorted_providers = agy_first + [
                    item for item in sorted_providers if item[0] != "Agy"
                ]

        for name, method, is_avail in sorted_providers:
            if not is_avail:
                continue

            t0 = time.monotonic()
            response = await self._call_provider(
                name, method, user_message, history, tools if name != "Gemini" else None
            )

            if getattr(self, "_last_batch_should_halt", False):
                response = self._last_batch_halt_message
                self._record_usage(name, int((time.monotonic() - t0) * 1000))
                break

            if response:
                self._record_usage(name, int((time.monotonic() - t0) * 1000))
                break

        if response is None:
            self._fallback_chain.mark_all_failed()
            self._emit_subsystem_health("llm", "down", "All providers failed")
            return self._fallback_chain.get_error_response()

        if self.fact_extractor:
            try:
                asyncio.create_task(
                    self.fact_extractor.extract_facts_async(user_message, response)
                )
            except Exception as e:
                print(f"   [!] Fact Extraction Trigger Failed: {e}")

        return response

    async def _chat_ollama(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_ollama(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_lmstudio(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_lmstudio(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_groq(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_groq(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_nvidia(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_nvidia(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_openrouter(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_openrouter(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_opencode(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_opencode(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_freellmapi(
        self, provider, build_messages_fn, user_message, history, tools, *args, **kwargs
    ):
        return await chat_freellmapi(
            provider,
            build_messages_fn,
            user_message,
            history,
            tools,
            self._tool_discovery_top_k,
            self._execute_tool_batch,
            self._discover_tools,
            self._initial_toolset,
            self._merge_tool_schemas,
            self._parse_tool_args,
            self._normalize_model_tool_call,
            self._compact_tool,
            self._tool_name_from_schema,
        )

    async def _chat_gemini(
        self, provider, build_messages_fn, user_message, history, tools=None
    ):
        return await chat_gemini(provider, build_messages_fn, user_message, history)

    async def _chat_agy(
        self, provider, build_messages_fn, user_message, history, tools=None, *args, **kwargs
    ):
        answer = await provider.ask(
            user_message,
            history=history or [],
            context=self._memory_context(user_message),
        )
        if answer:
            print(f"   🛰️ Antigravity answered ({len(answer)} chars)")
        return answer

    async def warmup_agy(self) -> bool:
        """Open the Antigravity ACP session before the first complex question."""
        provider = getattr(self._provider_registry, "agy", None)
        if provider is None or not hasattr(provider, "warmup"):
            return False
        return await provider.warmup()

    def close_agy(self) -> None:
        provider = getattr(self._provider_registry, "agy", None)
        if provider is not None and hasattr(provider, "close"):
            provider.close()


    async def _stream_provider(self, name: str, method, messages: list[dict], tools=None):
        if name == "Gemini":
            return await method(self._provider_registry.gemini, messages, tools)
        else:
            provider_attr = name.lower().replace(" ", "")
            provider_instance = getattr(self._provider_registry, provider_attr)
            return await method(provider_instance, messages, tools)

    async def stream_chat(
        self,
        user_message: str,
        history: list[dict[str, str]] | None = None,
        *,
        tools: list[dict] | None = None,
    ):
        self._fallback_chain.reset()
        messages = self._build_messages(user_message, history or [])

        providers = self._provider_registry.get_all_providers()
        base_providers = []
        for p in providers:
            pname = p["name"]
            if pname == "Ollama":
                available = p["provider"].available
                handler = self._stream_ollama
            elif pname == "LM Studio":
                available = p["provider"].available
                handler = self._stream_lmstudio
            elif pname == "Groq":
                available = p["provider"].client is not None
                handler = self._stream_groq
            elif pname == "Nvidia":
                available = p["provider"].client is not None
                handler = self._stream_nvidia
            elif pname == "Gemini":
                available = p["provider"].client is not None
                handler = self._stream_gemini
            elif pname == "OpenRouter":
                available = p["provider"].client is not None
                handler = self._stream_openrouter
            elif pname == "OpenCode":
                available = p["provider"].client is not None
                handler = self._stream_opencode
            elif pname == "FreeLLMAPI":
                available = p["provider"].client is not None
                handler = self._stream_freellmapi
            else:
                continue

            base_providers.append(
                {
                    "name": pname,
                    "handler": handler,
                    "available": available,
                    "latency_profile": p["latency"],
                    "reasoning_strength": p["reasoning"],
                    "local": p["local"],
                }
            )

        # For stream_chat, we just use a general intent for sorting
        sorted_providers = self._fallback_config.sort_providers(base_providers, "general")

        for name, method, is_avail in sorted_providers:
            if not is_avail:
                continue

            streamed_at_least_one = False
            try:
                # call the stream method
                gen = await self._stream_provider(name, method, messages, tools)
                if isinstance(gen, str):
                    streamed_at_least_one = True
                    yield gen
                    return
                async for chunk in gen:
                    streamed_at_least_one = True
                    yield chunk
                return  # If we finished successfully, we are done
            except Exception as e:
                print(f"   [!] stream_chat failed for {name}: {e}")
                if streamed_at_least_one:
                    # propagated exception since we already yielded tokens
                    raise e

        self._fallback_chain.mark_all_failed()
        self._emit_subsystem_health("llm", "down", "All stream providers failed")
        yield self._fallback_chain.get_error_response()

    async def _stream_ollama(self, provider, messages, tools):
        from assistant.llm_providers import stream_ollama
        return stream_ollama(provider, messages, tools)

    async def _stream_lmstudio(self, provider, messages, tools):
        from assistant.llm_providers import stream_lmstudio
        return stream_lmstudio(provider, messages, tools)

    async def _stream_groq(self, provider, messages, tools):
        from assistant.llm_providers import stream_groq
        return stream_groq(provider, messages, tools)

    async def _stream_nvidia(self, provider, messages, tools):
        from assistant.llm_providers import stream_nvidia
        return stream_nvidia(provider, messages, tools)

    async def _stream_openrouter(self, provider, messages, tools):
        from assistant.llm_providers import stream_openrouter
        return stream_openrouter(provider, messages, tools)

    async def _stream_opencode(self, provider, messages, tools):
        from assistant.llm_providers import stream_opencode
        return stream_opencode(provider, messages, tools)

    async def _stream_freellmapi(self, provider, messages, tools):
        from assistant.llm_providers import stream_freellmapi
        return stream_freellmapi(provider, messages, tools)

    async def _stream_gemini(self, provider, messages, tools):
        from assistant.llm_providers import stream_gemini
        return stream_gemini(provider, messages, tools)

    def get_memory_stats(self) -> dict[str, Any]:
        stats = {}
        if self.long_term_memory:
            ltm_stats = self.long_term_memory.get_stats()
            stats["long_term"] = ltm_stats
        return stats
