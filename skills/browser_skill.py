"""
Browser Skill - Playwright + opportunistic CDP browser automation
with token-budgeted output for local 4k-context models.
"""

import asyncio
import os
import shutil
import socket
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from assistant.logger import get_logger
from skills.base_skill import BaseSkill, skill

logger = get_logger("browser_skill")

_CDP_URL = os.getenv("BUDDY_CDP_URL", "http://127.0.0.1:9222")
_BROWSER_MAX_CHARS = int(os.getenv("BUDDY_BROWSER_MAX_CHARS", "1800"))
_PROFILE_DIR = Path(
    os.getenv(
        "BUDDY_BROWSER_PROFILE",
        str(Path.home() / ".local" / "share" / "buddy" / "browser-profile"),
    )
)


def cdp_available(host: str = "127.0.0.1", port: int = 9222, timeout: float = 0.25) -> bool:
    """Return True when a Chromium/Brave CDP endpoint is listening."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


async def _resolve_youtube_html(query: str, timeout: float = 4.5) -> tuple[str, str] | None:
    """Fast IPv4 YouTube search page lookup (~0.8s, avoids IPv6 stalls)."""
    curl = shutil.which("curl")
    if not curl:
        return None
    import re

    search_url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
    try:
        proc = await asyncio.create_subprocess_exec(
            curl,
            "-4",
            "-fsS",
            "--max-time",
            str(int(max(1, timeout))),
            "-A",
            "Mozilla/5.0",
            search_url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout + 0.5)
        if proc.returncode != 0:
            return None
        html = stdout.decode("utf-8", errors="ignore")
        match = re.search(
            r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})".*?"title":\{"runs":\[\{"text":"([^"]+)"',
            html,
        )
        if match:
            vid, title = match.group(1), match.group(2)
            return title[:80], f"https://www.youtube.com/watch?v={vid}"
        vid_only = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        if vid_only:
            return query, f"https://www.youtube.com/watch?v={vid_only.group(1)}"
    except Exception as exc:
        logger.debug("YouTube HTML lookup failed: %s", exc)
    return None


async def resolve_youtube_video(query: str, timeout: float = 6.0) -> tuple[str, str] | None:
    """Resolve the top YouTube video (title, watch_url) for a query."""
    clean = (query or "").strip()
    if not clean:
        return None

    fast = await _resolve_youtube_html(clean)
    if fast:
        return fast

    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            ytdlp,
            "-4",
            "--no-warnings",
            "--no-playlist",
            "--flat-playlist",
            "--default-search",
            "ytsearch1",
            "--print",
            "title",
            "--print",
            "url",
            "--",
            clean,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        if proc.returncode != 0:
            return None
        lines = [ln.strip() for ln in stdout.decode(errors="replace").splitlines() if ln.strip()]
        if len(lines) >= 2 and lines[1].startswith(("http://", "https://")):
            return lines[0][:80], lines[1]
        if len(lines) == 1 and lines[0].startswith(("http://", "https://")):
            return clean, lines[0]
    except Exception as exc:
        logger.debug("yt-dlp lookup failed: %s", exc)
    return None


def _pick_browser_executable() -> str | None:
    if os.name == "nt":
        win_candidates = (
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
            / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(os.environ.get("LOCALAPPDATA", ""))
            / "BraveSoftware/Brave-Browser/Application/brave.exe",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
            / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
            / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
            / "Microsoft/Edge/Application/msedge.exe",
        )
        for path in win_candidates:
            if path.is_file():
                return str(path)
    for name in ("brave", "google-chrome-stable", "google-chrome", "chromium", "chromium-browser"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


@skill(
    name="browser",
    description="Web browser automation (Brave/Chromium CDP or Playwright): navigate, search, play YouTube, click, extract concise text.",
    keywords=[
        "browse",
        "search the web",
        "open website",
        "read page",
        "click link",
        "extract content",
        "list tabs",
    ],
)
class BrowserSkill(BaseSkill):
    _playwright = None
    _browser = None
    _context = None
    _page = None
    _via_cdp: bool = False
    _lock = asyncio.Lock()

    def __init__(self):
        super().__init__()

    @staticmethod
    def _normalize_command(command: str) -> dict[str, Any]:
        """Convert generic browser commands into structured browser tools."""
        text = (command or "").strip()
        lower = text.lower()

        if not text:
            return {"tool_name": ""}

        youtube_play_intent = "youtube" in lower and (
            any(word in lower for word in ("play", "song", "music"))
            or "search youtube for" in lower
            or (
                " on youtube" in lower
                and lower.split(" on youtube", 1)[0].strip()
                not in {"", "search", "search for", "open", "open youtube", "youtube"}
            )
        )
        if youtube_play_intent:
            # Extract song/video query cleanly (case-insensitive, word-bounded
            # so words like "display" or "replay" are not mangled).
            import re

            cleaned = text
            for pat in (
                "open chrome and search for youtube in it",
                "open brave and search for youtube in it",
                "open chrome",
                "open brave",
                "search for youtube",
                "search youtube for",
                "on youtube",
                "in youtube",
                "youtube",
                "search for",
                "search",
                "and play",
                "play",
                "song",
                "in it",
            ):
                cleaned = re.sub(rf"\b{re.escape(pat)}\b", " ", cleaned, flags=re.IGNORECASE)
            query = " ".join(cleaned.split()).strip(" ,.")
            if query:
                return {"tool_name": "browser_play_youtube", "query": query}

        if "list tabs" in lower or "open tabs" in lower:
            return {"tool_name": "browser_list_tabs"}

        if "search for " in lower:
            query = text[lower.index("search for ") + len("search for ") :].strip(" .")
            return {"tool_name": "browser_search", "query": query}

        if lower.startswith("search "):
            query = text[len("search ") :].strip(" .")
            return {"tool_name": "browser_search", "query": query}

        if lower in {"open chrome", "open brave", "open browser", "launch chrome", "launch brave"}:
            browser_name = "chrome" if "chrome" in lower else "brave"
            return {"tool_name": "browser_open", "browser": browser_name}

        if lower.startswith("open "):
            target = text[len("open ") :].strip()
            for prefix in ("website ", "site ", "url "):
                if target.lower().startswith(prefix):
                    target = target[len(prefix) :].strip()
            if " and search for " in lower:
                target = text[
                    lower.index(" and search for ") + len(" and search for ") :
                ].strip(" .")
                return {"tool_name": "browser_search", "query": target}
            if "." in target or "http" in target or "www" in target:
                return {"tool_name": "browser_navigate", "url": target}
            return {"tool_name": "browser_search", "query": target}

        return {"tool_name": ""}

    @classmethod
    async def _ensure_browser(cls):
        """Attach to live CDP browser if available, else launch a persistent browser."""
        try:
            from playwright.async_api import async_playwright
        except ImportError as err:
            raise RuntimeError(
                "Playwright is not installed. Please run 'pip install playwright' and 'playwright install'"
            ) from err

        async with cls._lock:
            if cls._page is not None and not cls._page.is_closed():
                return

            if cls._playwright is None:
                cls._playwright = await async_playwright().start()

            if cdp_available():
                try:
                    logger.info("Connecting to live browser over CDP (%s)...", _CDP_URL)
                    cls._browser = await cls._playwright.chromium.connect_over_cdp(_CDP_URL)
                    cls._via_cdp = True
                    contexts = cls._browser.contexts
                    cls._context = contexts[0] if contexts else await cls._browser.new_context()
                    pages = cls._context.pages
                    cls._page = pages[-1] if pages else await cls._context.new_page()
                    return
                except Exception as exc:
                    logger.warning("CDP attach failed, falling back to Playwright context: %s", exc)
                    cls._via_cdp = False

            try:
                _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
                launch_args: dict[str, Any] = {
                    "headless": False,
                    "viewport": {"width": 1280, "height": 800},
                }
                system_browser = _pick_browser_executable()
                if system_browser:
                    launch_args["executable_path"] = system_browser
                cls._context = await cls._playwright.chromium.launch_persistent_context(
                    str(_PROFILE_DIR), **launch_args
                )
                cls._browser = cls._context.browser
                cls._via_cdp = False
                pages = cls._context.pages
                cls._page = pages[0] if pages else await cls._context.new_page()
            except Exception as e:
                logger.error("Failed to start Playwright: %s", e)
                raise RuntimeError(
                    f"Playwright failed to start. Ensure Brave/Chromium is installed. Error: {e}"
                ) from e

    async def handle_tool_call(
        self, args: dict[str, Any], context: dict[str, Any] = None
    ) -> str:
        """Handle native tool execution from LLM. args must include 'tool_name'."""
        tool_name = args.get("tool_name", "") or args.get("command", "")
        if tool_name == "browser" or (tool_name and " " in str(tool_name)):
            normalized = self._normalize_command(str(tool_name))
            if normalized.get("tool_name"):
                args = {**args, **normalized}
                tool_name = normalized["tool_name"]

        # Fast-path open / YouTube playback: if no CDP is active, avoid spawning an extra
        # Playwright window when the desktop browser can open it directly.
        if tool_name == "browser_open" and not cdp_available() and os.name != "nt":
            try:
                from assistant.platform import get_backend

                requested_browser = str(args.get("browser") or "brave").strip().lower()
                if await asyncio.to_thread(get_backend().open_app, requested_browser):
                    return f"Opened {requested_browser.capitalize()}."
            except Exception as exc:
                logger.debug("Desktop browser open fallback to Playwright: %s", exc)

        if tool_name == "browser_play_youtube" and not cdp_available() and os.name != "nt":
            query = str(args.get("query", "")).strip()
            if not query:
                return "Browser Error: Missing YouTube search query."
            resolved = await resolve_youtube_video(query)
            if resolved:
                title, watch_url = resolved
            else:
                title, watch_url = query, f"https://www.youtube.com/results?search_query={quote_plus(query)}"
            try:
                from assistant.platform import get_backend

                if await asyncio.to_thread(get_backend().open_url, watch_url, "brave"):
                    return f"Playing '{title}' in Brave ({watch_url})."
            except Exception as exc:
                logger.debug("Desktop browser launch fallback to Playwright: %s", exc)

        await self._ensure_browser()

        try:
            if tool_name == "browser_open":
                return "Browser is ready."

            if tool_name == "browser_navigate":
                url = str(args.get("url", "")).strip()
                if not url:
                    return "Browser Error: Missing URL."
                if not url.lower().startswith(("http://", "https://")):
                    url = "https://" + url
                await self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
                title = (await self._page.title())[:60]
                return f"Opened '{title or url}' ({self._page.url})."

            elif tool_name == "browser_search":
                query = str(args.get("query", "")).strip()
                engine = (args.get("engine") or "google").strip().lower()
                if not query:
                    return "Browser Error: Missing search query."
                if engine == "duckduckgo":
                    url = f"https://duckduckgo.com/?q={quote_plus(query)}"
                elif engine == "bing":
                    url = f"https://www.bing.com/search?q={quote_plus(query)}"
                elif engine == "youtube":
                    url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
                else:
                    url = f"https://www.google.com/search?q={quote_plus(query)}"
                await self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
                return f"Searched {engine} for '{query}'."

            elif tool_name == "browser_play_youtube":
                query = str(args.get("query", "")).strip()
                if not query:
                    return "Browser Error: Missing YouTube query."
                resolved = await resolve_youtube_video(query)
                if resolved:
                    title, watch_url = resolved
                    await self._page.goto(watch_url, wait_until="domcontentloaded", timeout=15000)
                    return f"Playing '{title}' ({watch_url})."
                url = f"https://www.youtube.com/results?search_query={quote_plus(query)}"
                await self._page.goto(url, wait_until="domcontentloaded", timeout=15000)
                try:
                    await self._page.wait_for_selector("ytd-video-renderer a#video-title", timeout=5000)
                    first = self._page.locator("ytd-video-renderer a#video-title").first
                    title = (await first.inner_text()).strip()[:80]
                    await first.click()
                    return f"Playing '{title or query}' on YouTube."
                except Exception:
                    return f"Opened YouTube search for '{query}'."

            elif tool_name == "browser_list_tabs":
                pages = self._context.pages if self._context else []
                lines = []
                for idx, page in enumerate(pages[:10], start=1):
                    try:
                        p_title = (await page.title()).strip()[:50] or "(untitled)"
                    except Exception:
                        p_title = "(untitled)"
                    lines.append(f"{idx}. {p_title} — {page.url[:70]}")
                return "Open tabs:\n" + "\n".join(lines) if lines else "No open browser tabs."

            elif tool_name == "browser_extract_text":
                title = (await self._page.title()).strip()[:80]
                text = await self._page.evaluate("document.body ? document.body.innerText : ''")
                compact = " ".join(str(text or "").split())
                limit = max(300, _BROWSER_MAX_CHARS)
                if len(compact) > limit:
                    compact = compact[:limit].rstrip() + "…"
                return f"Title: {title}\nURL: {self._page.url}\n{compact}"

            elif tool_name == "browser_click":
                selector = str(args.get("selector", "")).strip()
                await self._page.click(selector, timeout=5000)
                try:
                    await self._page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass
                return f"Clicked '{selector}'."

            elif tool_name == "browser_type":
                selector = str(args.get("selector", "")).strip()
                text = str(args.get("text", ""))
                await self._page.fill(selector, text, timeout=5000)
                return f"Typed text into '{selector}'."

            else:
                return f"Error: Unknown tool '{tool_name}' for browser skill."

        except Exception as e:
            logger.error("Browser Tool Error: %s", e)
            return f"Browser Error: {str(e)}"

    async def handle(self, text: str, context: dict[str, Any] | None = None) -> str:
        """Fallback handler if reached by simple keyword."""
        normalized = self._normalize_command(text)
        if normalized.get("tool_name"):
            return await self.handle_tool_call(normalized, context)
        return "I am a browser automation tool. Tell me a website, search query, or song to play on YouTube."

    def get_tool_schema(self) -> list[dict[str, Any]]:
        """Export browser capabilities as compact OpenAI native tools."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "browser_play_youtube",
                    "description": "Search YouTube and immediately open and play the top video/song in one step.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Song or video name to search and play on YouTube.",
                            }
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browser_search",
                    "description": "Open a search engine (google, youtube, duckduckgo, bing) in the browser and search for a query.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "The search query to look up.",
                            },
                            "engine": {
                                "type": "string",
                                "description": "Optional search engine: google, youtube, duckduckgo, or bing.",
                                "enum": ["google", "youtube", "duckduckgo", "bing"],
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browser_navigate",
                    "description": "Navigate the browser to a specific URL.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "url": {
                                "type": "string",
                                "description": "The URL to navigate to (e.g., 'https://en.wikipedia.org').",
                            }
                        },
                        "required": ["url"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browser_extract_text",
                    "description": "Extract concise visible text (capped for 4k context) from the active webpage.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browser_list_tabs",
                    "description": "List up to 10 currently open browser tabs (title and URL).",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browser_click",
                    "description": "Click an element on the active page by CSS selector or text (e.g., 'text=Log In').",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "selector": {
                                "type": "string",
                                "description": "CSS selector or text locator.",
                            }
                        },
                        "required": ["selector"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "browser_type",
                    "description": "Type text into an input field on the active page.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "selector": {
                                "type": "string",
                                "description": "CSS selector for the input field.",
                            },
                            "text": {
                                "type": "string",
                                "description": "The text to type.",
                            },
                        },
                        "required": ["selector", "text"],
                    },
                },
            },
        ]

    @classmethod
    async def cleanup_all(cls):
        """Close playwright context before exit (without closing an external CDP browser)."""
        if cls._context and not cls._via_cdp:
            await cls._context.close()
        cls._context = None
        if cls._browser and not cls._via_cdp:
            await cls._browser.close()
        cls._browser = None
        cls._page = None
        cls._via_cdp = False
        if cls._playwright:
            await cls._playwright.stop()
            cls._playwright = None
