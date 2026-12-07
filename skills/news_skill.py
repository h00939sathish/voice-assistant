"""
News Skill - Fetches real headlines via Google News RSS
"""

import logging
import xml.etree.ElementTree as ET
from typing import Any

import aiohttp

from skills.base_skill import BaseSkill, skill

logger = logging.getLogger(__name__)


@skill(
    name="news",
    keywords=["news", "headlines", "latest news", "what's happening", "current events"],
    description="Fetches latest news headlines",
    priority=4,
    requires_internet=True,
)
class NewsSkill(BaseSkill):
    """Fetches real news headlines via the Google News RSS feed."""

    RSS_URL = "https://news.google.com/rss/search"

    async def handle(self, text: str, context: dict[str, Any]) -> str | None:
        # Extract topic
        import re

        topic = "world"
        m = re.search(r"(?:news|headlines)\s+(?:about|on|for)\s+(.+)", text, re.I)
        if m:
            topic = m.group(1).strip()
        else:
            short = re.fullmatch(
                r"(?:the\s+)?(?:latest\s+)?([a-z]+(?:\s+[a-z]+)?)\s+(?:news|headlines)",
                text.strip().lower(),
            )
            if short:
                topic = short.group(1).strip()

        try:
            params = {
                "q": topic,
                "hl": "en-US",
                "gl": "US",
                "ceid": "US:en",
            }
            headers = {"User-Agent": "Mozilla/5.0 (BuddyAssistant)"}

            async with aiohttp.ClientSession() as session:
                async with session.get(
                    self.RSS_URL,
                    params=params,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as resp:
                    if resp.status != 200:
                        logger.error("News RSS returned HTTP %s", resp.status)
                        return f"I couldn't fetch news about {topic} right now. Try again later."
                    body = await resp.read()

            root = ET.fromstring(body)
            items = root.findall(".//item")[:5]
            if items:
                lines = [f"Here are the latest headlines about {topic}:"]
                for item in items:
                    title = (item.findtext("title") or "").strip()
                    source = (item.findtext("source") or "").strip()
                    if title:
                        lines.append(f"• {title}" + (f" ({source})" if source else ""))
                return "\n".join(lines)

            return f"I couldn't fetch news about {topic} right now. Try again later."

        except Exception as e:
            logger.error(f"News fetch failed: {e}")
            return f"I had trouble fetching the news: {e}"
