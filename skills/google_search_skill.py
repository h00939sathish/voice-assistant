"""
Google Search Skill — searches via Google Custom Search API.
Runs as an MCP-isolated subprocess to keep aiohttp/requests out of the main process heap.
"""

import asyncio
import os
import re
import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from skills.base_skill import BaseSkill, skill


@skill(
    name="google_search",
    keywords=["search for", "google for", "search google for", "google search", "find info on", "look up"],
    description="Searches the web using Google Custom Search API or a keyless HTTP fallback",
    mcp_isolated=True,  # ← runs as subprocess: aiohttp stays out of main process
)
class GoogleSearchSkill(BaseSkill):
    """Web search via Google Custom Search API with keyless DuckDuckGo/Bing fallback."""

    _QUERY_PREFIXES = (
        "search google for",
        "google search",
        "search for",
        "google for",
        "find info on",
        "look up",
        "who is",
        "what is",
        "google",
    )

    _LEADING_FILLER_RE = re.compile(
        r"^(?:(?:hey|ok|okay|please|buddy|can you|could you|would you|will you|"
        r"do you mind|kindly)[,\s]+)+",
        re.IGNORECASE,
    )

    @classmethod
    def _clean_query(cls, query: str) -> str:
        search_term = (query or "").strip()
        # Strip conversational lead-ins before command prefixes so
        # "can you search for cats" becomes "cats", not a sentence search.
        search_term = cls._LEADING_FILLER_RE.sub("", search_term).strip()
        lowered = search_term.lower()
        # Longest prefix first: "google search cats" must not become
        # "search cats" after stripping the bare "google".
        for kw in sorted(cls._QUERY_PREFIXES, key=len, reverse=True):
            if lowered.startswith(kw):
                search_term = search_term[len(kw) :].strip()
                break
        return search_term

    async def _fallback_search(self, search_term: str) -> str:
        """Fall back to keyless DuckDuckGo HTTP search when Google keys are unset."""
        try:
            from assistant.web_agent import quick_search_http

            results = await asyncio.wait_for(
                quick_search_http(search_term, max_results=3), timeout=6.0
            )
        except Exception as e:
            return f"I can't search the web right now: {e}"

        if not results:
            return f"No results found for '{search_term}'."

        lines = [f"Here's what I found for '{search_term}':\n"]
        for r in results[:3]:
            snippet = r.get("snippet", "")
            lines.append(f"🔹 {r['title']}\n   {snippet}\n   {r['url']}")
        return "\n\n".join(lines)

    async def handle(self, query: str, context: dict) -> str:
        search_term = self._clean_query(query)
        if not search_term:
            return "What would you like me to search for?"

        # Use standard Google API key (same key works for Custom Search if enabled)
        api_key = os.getenv("YOUTUBE_API_KEY") or os.getenv("GOOGLE_API_KEY")
        cx = os.getenv("GOOGLE_SEARCH_ENGINE_ID")

        if not api_key or not cx:
            return await self._fallback_search(search_term)

        try:
            import aiohttp

            url = "https://www.googleapis.com/customsearch/v1"
            params = {"key": api_key, "cx": cx, "q": search_term, "num": 3}

            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url, params=params, timeout=aiohttp.ClientTimeout(total=8)
                ) as resp:
                    if resp.status != 200:
                        return f"Google search returned status {resp.status}."
                    data = await resp.json()

            items = data.get("items", [])
            if not items:
                return f"No results found for '{search_term}'."

            lines = [f"Here's what I found for '{search_term}':\n"]
            for item in items:
                lines.append(
                    f"🔹 {item.get('title')}\n"
                    f"   {item.get('snippet')}\n"
                    f"   {item.get('link')}"
                )
            return "\n\n".join(lines)

        except Exception as e:
            return f"Search failed: {e}"


# ── MCP Subprocess Entry Point ──────────────────────────────────────────────
# When Buddy spawns this file as a subprocess, Python calls this block.
# The JSON-lines server reads requests from stdin and writes results to stdout.
if __name__ == "__main__":
    from assistant.mcp_skill_server import run_skill_server

    run_skill_server(GoogleSearchSkill())
