"""Time Skill - Tells the current time."""

import datetime
from typing import Any

from skills.base_skill import BaseSkill, skill


@skill(
    name="time",
    keywords=[
        "what time",
        "what's the time",
        "what is the time",
        "current time",
        "tell me the time",
        "time is it",
    ],
    description="Tells the current time",
    priority=10,  # High priority - simple, fast response
)
class TimeSkill(BaseSkill):
    """Tells the current time."""

    async def handle(self, text: str, context: Any) -> str | None:
        """Return current time in HH:MM format."""
        now = datetime.datetime.now()
        return f"The time is {now.strftime('%I:%M %p')}"  # 12-hour format with AM/PM
