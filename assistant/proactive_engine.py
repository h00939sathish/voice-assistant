import json
import logging
import os
import sqlite3
import time
from datetime import datetime

import psutil

from config import (
    BASE_DIR,
    DESKTOP_AWARENESS_ENABLED,
    DESKTOP_AWARENESS_HISTORY,
    DESKTOP_AWARENESS_INTERVAL,
    DESKTOP_AWARENESS_OCR,
    PROACTIVE_SETTINGS,
)

logger = logging.getLogger(__name__)

STATE_PATH = BASE_DIR / "data" / "proactive_state.json"
REMINDERS_DB = BASE_DIR / "cache" / "reminders.db"
STATE_TTL_SECONDS = 7 * 86400


class ProactiveEngine:
    """
    Engine for generating proactive suggestions based on system state, time,
    and desktop awareness (screen context).
    Run check_triggers() periodically from the main loop.

    Only two kinds of unprompted speech are allowed by default:

    * real events (low battery, low memory)
    * the morning and evening briefings

    Cooldowns are persisted, so restarting Buddy does not replay a briefing or
    an alert that was already delivered today.
    """

    def __init__(self, memory_system=None, personality=None, state_path=None):
        self.settings = PROACTIVE_SETTINGS
        self.memory_system = memory_system
        self.personality = personality
        self.task_executor = None
        self.state_path = (
            os.fspath(state_path) if state_path is not None else os.fspath(STATE_PATH)
        )
        self.started_at = time.time()
        self.last_check = 0.0
        self.triggered_events = {
            "battery_low": 0.0,
            "low_memory": 0.0,
            "morning_briefing": 0.0,
            "evening_briefing": 0.0,
            "idle_reminder": 0.0,
            "memory_recall": 0.0,
            # "screen_issue": 0,  # Disabled - unstable
        }
        self.triggered_events.update(self._load_state())
        self.COOLDOWNS = {
            "battery_low": 1800,
            "low_memory": 1800,
            "morning_briefing": 86400,
            "evening_briefing": 86400,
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
            last_activity_time: Timestamp of the last user interaction.
        """
        if not self.settings.get("ENABLED", False):
            return None

        now = time.time()

        # Never speak over the tail of a restart or a fresh conversation.
        if now - self.started_at < self.settings.get("STARTUP_GRACE_SECONDS", 180):
            return None
        if now - last_activity_time < self.settings.get(
            "QUIET_AFTER_INTERACTION_SECONDS", 120
        ):
            return None

        if now - self.last_check < self.settings.get("CHECK_INTERVAL", 180):
            return None
        self.last_check = now

        for check in (
            self._check_battery,
            self._check_low_memory,
            self._check_briefing,
        ):
            suggestion = check()
            if suggestion:
                return suggestion

        if self.settings.get("IDLE_CHECKINS", False):
            suggestion = self._check_idle(last_activity_time)
            if suggestion:
                return suggestion

        if self.settings.get("CONTEXT_AWARENESS", False):
            suggestion = self._check_memory_context()
            if suggestion:
                return suggestion

        # suggestion = self._check_screen_context()
        # if suggestion:
        #     return suggestion

        return None

    def _line(self, trigger: str, fallback: str, **fields) -> str:
        """Render an in-character remark when a personality is attached."""
        if self.personality is not None:
            rendered = self.personality.proactive_line(trigger, **fields)
            if rendered:
                return rendered
        return fallback

    def _load_state(self) -> dict[str, float]:
        """Read persisted cooldowns so a restart does not replay announcements."""
        try:
            with open(self.state_path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}

        now = time.time()
        state = {}
        for key, value in raw.items():
            if (
                isinstance(value, (int, float))
                and now - value < STATE_TTL_SECONDS
                and key in self.triggered_events
            ):
                state[key] = float(value)
        return state

    def _save_state(self) -> None:
        """Persist cooldowns atomically; a failure only costs one replay."""
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp_path = f"{self.state_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        key: value
                        for key, value in self.triggered_events.items()
                        if value
                    },
                    handle,
                )
            os.replace(tmp_path, self.state_path)
        except OSError as e:
            logger.debug(f"Could not persist proactive state: {e}")

    def _check_battery(self) -> str | None:
        """Check battery level against threshold"""
        if not hasattr(psutil, "sensors_battery"):
            return None

        try:
            battery = psutil.sensors_battery()
        except Exception:
            return None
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

    def _due_briefing(self, now: datetime) -> str | None:
        """Return which scheduled briefing is due at ``now``, if any."""
        if not self.settings.get("BRIEFING_ENABLED", True):
            return None

        hour = now.hour
        morning = int(self.settings.get("MORNING_HOUR", 8))
        evening = int(self.settings.get("EVENING_HOUR", 21))

        # A two-hour window means a late start still gets its briefing,
        # without speaking in the middle of the night.
        if morning <= hour < min(morning + 2, 24):
            return "morning"
        if evening <= hour < min(evening + 2, 24):
            return "evening"
        return None

    def _check_briefing(self) -> str | None:
        """Speak the morning or evening summary once per day."""
        now = datetime.now()
        kind = self._due_briefing(now)
        if kind is None:
            return None

        trigger = f"{kind}_briefing"
        if not self._can_trigger(trigger):
            return None

        try:
            briefing = self._build_briefing(kind, now)
        except Exception as e:
            logger.warning(f"Could not build the {kind} briefing: {e}")
            return None
        self._mark_triggered(trigger)
        return briefing

    def _build_briefing(self, kind: str, now: datetime) -> str:
        """Compose a short briefing from facts the engine can verify."""
        date_text = f"{now:%A}, {now:%B} {now.day}"
        if kind == "morning":
            parts = [f"Good morning. It's {date_text}."]
        else:
            parts = [f"Good evening. It's {date_text}."]

        battery = (
            psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        )
        if battery is not None:
            if battery.power_plugged:
                parts.append(f"Battery is at {battery.percent:.0f}% and charging.")
            else:
                parts.append(f"Battery is at {battery.percent:.0f}%.")

        try:
            memory = psutil.virtual_memory()
            if memory.percent >= 85:
                available_gb = memory.available / (1024**3)
                parts.append(
                    f"Memory is tight, with {available_gb:.1f} gigabytes free."
                )
        except Exception:
            pass

        pending = self._pending_task_count()
        if pending == 1:
            parts.append("One task is still waiting in the queue.")
        elif pending > 1:
            parts.append(f"{pending} tasks are still waiting in the queue.")

        due = self._due_reminders(now)
        if len(due) == 1:
            parts.append(f"One reminder is due: {due[0]}.")
        elif due:
            listed = "; ".join(due[:3])
            parts.append(f"Reminders due soon: {listed}.")

        if len(parts) == 1:
            parts.append("Nothing needs your attention right now.")

        if kind == "morning":
            parts.append("What would you like to start with?")
        else:
            parts.append("Anything you want me to wrap up before the day ends?")
        return " ".join(parts)

    def _pending_task_count(self) -> int:
        """Count queued tasks, when a task executor has been attached."""
        if self.task_executor is None:
            return 0
        try:
            return len(self.task_executor.get_pending_tasks())
        except Exception:
            return 0

    def _due_reminders(self, now: datetime) -> list[str]:
        """Messages for reminders due between five minutes ago and tomorrow."""
        if not os.path.exists(REMINDERS_DB):
            return []

        try:
            with sqlite3.connect(REMINDERS_DB) as conn:
                rows = conn.execute(
                    "SELECT message, trigger_time FROM reminders "
                    "WHERE status = 'pending' AND trigger_time IS NOT NULL"
                ).fetchall()
        except sqlite3.Error:
            return []

        horizon = now.timestamp() + 86400
        due: list[str] = []
        for message, trigger_time in rows:
            try:
                when = datetime.fromisoformat(str(trigger_time)).timestamp()
            except ValueError:
                continue
            if now.timestamp() - 300 <= when <= horizon:
                due.append(str(message))
        return due

    def _check_memory_context(self) -> str | None:
        """Periodically surface a relevant memory unasked."""
        if not self.memory_system or not self.settings.get("CONTEXT_AWARENESS", False):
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
        self._save_state()
