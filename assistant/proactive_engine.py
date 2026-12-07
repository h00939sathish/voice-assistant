import logging
import time
from datetime import datetime

import psutil

from config import (
    DESKTOP_AWARENESS_ENABLED,
    DESKTOP_AWARENESS_HISTORY,
    DESKTOP_AWARENESS_INTERVAL,
    DESKTOP_AWARENESS_OCR,
    PROACTIVE_SETTINGS,
)

logger = logging.getLogger(__name__)


class ProactiveEngine:
    """
    Engine for generating proactive suggestions based on system state, time,
    and desktop awareness (screen context).
    Run check_triggers() periodically from the main loop.
    """

    def __init__(self, memory_system=None, personality=None):
        self.settings = PROACTIVE_SETTINGS
        self.memory_system = memory_system
        self.personality = personality
        self.last_check = time.time()
        self.triggered_events = {
            "battery_low": 0,
            "low_memory": 0,
            "morning_greeting": 0,
            "night_mode": 0,
            "idle_reminder": 0,
            "memory_recall": 0,
            # "screen_issue": 0,  # Disabled - unstable
        }
        self.COOLDOWNS = {
            "battery_low": 1800,
            "low_memory": 1800,
            "morning_greeting": 86400,
            "night_mode": 43200,
            "idle_reminder": 7200,
            "memory_recall": 86400,
            # "screen_issue": 300,  # Disabled
        }

        # Desktop Awareness
        self.desktop_awareness = None
        if DESKTOP_AWARENESS_ENABLED:
            try:
                from assistant.desktop_awareness import DesktopAwareness

                self.desktop_awareness = DesktopAwareness(
                    interval=DESKTOP_AWARENESS_INTERVAL,
                    ocr_enabled=DESKTOP_AWARENESS_OCR,
                    history_size=DESKTOP_AWARENESS_HISTORY,
                )
                self.desktop_awareness.start()
            except Exception as e:
                logger.warning(f"   ⚠️ Desktop Awareness init failed: {e}")

        logger.info("   🧠 Proactive Engine initialized")

    def check_triggers(self, last_activity_time: float) -> str | None:
        """
        Check all triggers and return a suggestion string if active.
        Args:
            last_activity_time: Timestamp of last user interaction
        """
        if not self.settings.get("ENABLED", False):
            return None

        battery = (
            psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        )
        if battery and not battery.power_plugged and battery.percent < 15:
            return None

        now = time.time()
        if now - self.last_check < self.settings.get("CHECK_INTERVAL", 60):
            return None

        self.last_check = now

        suggestion = self._check_battery()
        if suggestion:
            return suggestion

        suggestion = self._check_low_memory()
        if suggestion:
            return suggestion

        suggestion = self._check_time_of_day()
        if suggestion:
            return suggestion

        suggestion = self._check_memory_context()
        if suggestion:
            return suggestion

        # suggestion = self._check_screen_context()
        # if suggestion:
        #     return suggestion

        suggestion = self._check_idle(last_activity_time)
        if suggestion:
            return suggestion

        return None

    def _line(self, trigger: str, fallback: str, **fields) -> str:
        """Render an in-character remark when a personality is attached."""
        if self.personality is not None:
            rendered = self.personality.proactive_line(trigger, **fields)
            if rendered:
                return rendered
        return fallback

    def _check_battery(self) -> str | None:
        """Check battery level against threshold"""
        if not hasattr(psutil, "sensors_battery"):
            return None

        battery = psutil.sensors_battery()
        if not battery or battery.power_plugged:
            return None

        threshold = self.settings.get("BATTERY_THRESHOLD", 20)

        if battery.percent <= threshold:
            if self._can_trigger("battery_low"):
                self._mark_triggered("battery_low")
                return self._line(
                    "battery_low",
                    f"Excuse me, your battery is at {battery.percent}%. "
                    "Shall I enable power saver mode?",
                    percent=battery.percent,
                )

        return None

    def _check_time_of_day(self) -> str | None:
        """Check for morning/night triggers"""
        current_hour = datetime.now().hour

        # Morning Greeting
        morning_start = self.settings.get("MORNING_HOUR", 8)
        if current_hour == morning_start:
            if self._can_trigger("morning_greeting"):
                self._mark_triggered("morning_greeting")
                return self._line(
                    "morning",
                    "Good morning! I've prepared your daily briefing. "
                    "Would you like to hear it?",
                )

        # Night Mode Suggestion
        night_start = self.settings.get("NIGHT_HOUR", 22)
        if current_hour >= night_start:
            if self._can_trigger("night_mode"):
                self._mark_triggered("night_mode")
                return self._line(
                    "night",
                    "It's getting late. Should I enable night mode and reduce "
                    "screen brightness?",
                )

        return None

    def _check_memory_context(self) -> str | None:
        """Periodically surface a relevant memory unasked."""
        if not self.memory_system or not self.settings.get("CONTEXT_AWARENESS", True):
            return None
        if not self._can_trigger("memory_recall"):
            return None
        try:
            stats = self.memory_system.get_stats()
            if not stats or stats.get("total_memories", 0) < 2:
                return None
            recent = self.memory_system.get_recent(limit=3, min_confidence=0.8)
            if recent:
                fact = recent[0]
                self._mark_triggered("memory_recall")
                return self._line(
                    "memory_recall",
                    f"By the way, I remember: {fact.content}. Would you like "
                    "me to expand on that?",
                    fact=fact.content,
                )
        except Exception:
            pass
        return None

    def _check_low_memory(self) -> str | None:
        """Check system memory (RAM) levels"""
        if not self.settings.get("LOW_MEMORY_WARNING_MB"):
            return None

        try:
            mem = psutil.virtual_memory()
            available_mb = mem.available / (1024 * 1024)
            threshold = self.settings.get("LOW_MEMORY_WARNING_MB", 512)

            if available_mb < threshold:
                if self._can_trigger("low_memory"):
                    self._mark_triggered("low_memory")
                    return self._line(
                        "low_memory",
                        f"Your computer is running low on memory "
                        f"({available_mb:.0f}MB available). Should I close "
                        "some applications?",
                        available_mb=f"{available_mb:.0f}",
                    )
        except Exception:
            pass
        return None

    def _check_idle(self, last_activity: float) -> str | None:
        """Check if user has been idle"""
        idle_duration = time.time() - last_activity
        threshold = self.settings.get("IDLE_THRESHOLD", 3600)

        if idle_duration > threshold:
            if self._can_trigger("idle_reminder"):
                self._mark_triggered("idle_reminder")
                return self._line(
                    "idle",
                    "I've noticed you've been quiet. Is there anything I can "
                    "help you with?",
                )

        return None

    def _check_screen_context(self) -> str | None:
        """Check desktop screen for errors or user struggles via OCR."""
        if not self.desktop_awareness:
            return None

        try:
            issue = self.desktop_awareness.detect_issues()
            if issue and self._can_trigger("screen_issue"):
                self._mark_triggered("screen_issue")
                return issue
        except Exception:
            pass

        return None

    def _can_trigger(self, event_name: str) -> bool:
        """Check if event is off cooldown"""
        last_time = self.triggered_events.get(event_name, 0)
        cooldown = self.COOLDOWNS.get(event_name, 3600)
        return (time.time() - last_time) > cooldown

    def _mark_triggered(self, event_name: str):
        """Update last trigger timestamp"""
        self.triggered_events[event_name] = time.time()
