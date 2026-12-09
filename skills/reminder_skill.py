"""
Reminder Skill — Full lifecycle: create, list, cancel, recurring.
Reminders are stored in cache/reminders.db and triggered via the Scheduler.
"""

import asyncio
import logging
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from skills.base_skill import BaseSkill, skill

logger = logging.getLogger(__name__)

_DB_PATH = Path(__file__).parent.parent / "cache" / "reminders.db"


@skill(
    name="reminder",
    keywords=[
        "remind",
        "reminder",
        "alarm",
        "timer",
        "schedule a reminder",
        "schedule reminder",
        "alert",
        "set a timer",
        "set an alarm",
        "list reminders",
        "show reminders",
        "cancel reminder",
        "delete reminder",
        "cancel all reminders",
        "google calendar",
        "add to calendar",
    ],
    description="Creates, lists, and cancels reminders and timers with SQLite persistence",
    priority=7,
)
class ReminderSkill(BaseSkill):
    """Full reminder lifecycle: create / list / cancel / recurring."""

    def __init__(self):
        super().__init__()
        self.db_path = _DB_PATH
        self._tts = None
        self._scheduler = None
        self._scheduler_loaded = False
        self._calendar_skill = None
        self._auto_calendar_sync = os.getenv(
            "REMINDER_AUTO_SYNC_CALENDAR", "false"
        ).lower() in {"1", "true", "yes"}
        raw_duration = os.getenv("REMINDER_CALENDAR_DEFAULT_MINUTES", "30")
        try:
            self._calendar_default_duration = max(1, int(raw_duration))
        except ValueError:
            self._calendar_default_duration = 30
            logger.warning(
                f"Invalid REMINDER_CALENDAR_DEFAULT_MINUTES ('{raw_duration}'). Defaulting to 30."
            )

        if self._auto_calendar_sync:
            try:
                pass
            except Exception as e:
                logger.warning(
                    f"REMINDER_AUTO_SYNC_CALENDAR is enabled, but Calendar integration is unavailable: {e}"
                )

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def set_tts_callback(self, tts):
        self._tts = tts

    def _get_connection(self):
        return sqlite3.connect(str(self.db_path), check_same_thread=False)

    def _init_db(self):
        try:
            with self._get_connection() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS reminders (
                        id          TEXT PRIMARY KEY,
                        message     TEXT NOT NULL,
                        trigger_time DATETIME,
                        cron_expr   TEXT,
                        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
                        status      TEXT DEFAULT 'pending'
                    )
                """)
        except Exception as e:
            logger.error(f"Failed to init reminder DB: {e}")

    def _get_scheduler(self):
        if not self._scheduler_loaded:
            try:
                from assistant.scheduler import Scheduler

                self._scheduler = Scheduler()
                self._scheduler.start()
                self._scheduler_loaded = True
                self._restore_jobs()
                logger.info("   ⏰ Scheduler started")
            except Exception as e:
                logger.error(f"Scheduler init failed: {e}")
        return self._scheduler

    def _wants_calendar_sync(self, text: str) -> bool:
        """Enable Google Calendar sync on explicit user phrasing or env toggle."""
        if self._auto_calendar_sync:
            return True
        markers = (
            "google calendar",
            "on calendar",
            "to calendar",
            "add to calendar",
            "calendar event",
            "schedule on calendar",
        )
        return any(m in text for m in markers)

    def _get_calendar_skill(self):
        """Lazy-load calendar skill without forcing auth prompts."""
        if self._calendar_skill is not None:
            return self._calendar_skill
        try:
            from skills.calendar_skill import CalendarSkill

            self._calendar_skill = CalendarSkill()
            return self._calendar_skill
        except Exception as e:
            logger.warning(f"Calendar integration unavailable: {e}")
            return None

    def _calendar_create_event_sync(
        self,
        summary: str,
        start_dt: datetime,
        duration_minutes: int,
        recurring_daily: bool = False,
    ) -> tuple[bool, str]:
        """
        Create a Google Calendar event if auth is already configured.
        Returns: (success, message)
        """
        cal = self._get_calendar_skill()
        if not cal:
            return False, "calendar integration unavailable"

        try:
            if not getattr(cal, "_auth_completed", False):
                cal._authenticate(interactive=False)
        except Exception:
            pass

        if not getattr(cal, "_auth_completed", False) or not getattr(
            cal, "service", None
        ):
            return False, "Google Calendar is not connected yet"

        # Ensure a timezone-aware datetime for Calendar API
        local_tz = datetime.now().astimezone().tzinfo
        if start_dt.tzinfo is None and local_tz is not None:
            start_dt = start_dt.replace(tzinfo=local_tz)
        end_dt = start_dt + timedelta(minutes=max(1, duration_minutes))

        if not recurring_daily:
            try:
                conflicts = cal._check_conflicts(start_dt, end_dt)
                if conflicts:
                    return False, f"calendar conflict with '{conflicts[0]}'"
            except Exception:
                pass

        event = {
            "summary": summary,
            "start": {"dateTime": start_dt.isoformat()},
            "end": {"dateTime": end_dt.isoformat()},
        }
        if recurring_daily:
            event["recurrence"] = ["RRULE:FREQ=DAILY"]

        try:
            cal.service.events().insert(calendarId="primary", body=event).execute()
            if recurring_daily:
                return True, "added recurring event to Google Calendar"
            return True, "added event to Google Calendar"
        except Exception as e:
            logger.error(f"Calendar sync failed: {e}")
            return False, "calendar API error"

    @staticmethod
    def _strip_calendar_markers(message: str) -> str:
        cleaned = re.sub(
            r"\s+(?:on|to)\s+(?:google\s+)?calendar\b.*$",
            "",
            message,
            flags=re.IGNORECASE,
        ).strip()
        return cleaned or message

    def _restore_jobs(self):
        """Re-schedule pending reminders after restart."""
        try:
            sched = self._scheduler
            if not sched:
                return
            with self._get_connection() as conn:
                cursor = conn.execute(
                    "SELECT id, message, trigger_time, cron_expr "
                    "FROM reminders WHERE status = 'pending'"
                )
                count = 0
                for rid, msg, trigger_str, cron in cursor.fetchall():

                    def make_cb(message: str, reminder_id: str):
                        def cb():
                            self._trigger_alert(message, reminder_id)

                        return cb

                    cb = make_cb(msg, rid)
                    if cron:
                        sched.schedule_cron(rid, cron, cb)
                        count += 1
                    elif trigger_str:
                        try:
                            dt = datetime.fromisoformat(trigger_str)
                            if dt > datetime.now():
                                sched.schedule_once(rid, dt, cb)
                                count += 1
                        except ValueError:
                            pass
            logger.info(f"   ⏰ Restored {count} pending reminders")
        except Exception as e:
            logger.error(f"Failed to restore jobs: {e}")

    def _trigger_alert(self, message: str, reminder_id: str):
        """Called when a reminder fires."""
        # Re-check status at fire time so cancelled reminders never announce.
        final_message = message
        is_recurring = False
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT message, status, cron_expr FROM reminders WHERE id=?",
                (reminder_id,),
            ).fetchone()
            if not row:
                return
            stored_message, status, cron_expr = row
            if status != "pending":
                logger.info(
                    f"Skipping inactive reminder '{reminder_id}' (status={status})"
                )
                return

            final_message = stored_message or message
            is_recurring = bool(cron_expr)
            if not is_recurring:
                conn.execute(
                    "UPDATE reminders SET status = 'completed' WHERE id = ?",
                    (reminder_id,),
                )

        logger.info(f"   ⏰ ALERT: {final_message}")
        print(f"\n⏰ REMINDER: {final_message}\n")

        if self._tts:
            try:
                if hasattr(self._tts, "speak"):
                    self._tts.speak(f"Reminder: {final_message}")
                else:
                    loop = asyncio.new_event_loop()
                    loop.run_until_complete(
                        self._tts.speak_streaming(f"Reminder: {final_message}")
                    )
                    loop.close()
            except Exception as e:
                logger.error(f"TTS for reminder failed: {e}")

    # ------------------------------------------------------------------
    # Intent handler
    # ------------------------------------------------------------------

    async def handle(self, text: str, context: dict[str, Any]) -> str:
        lower = text.lower()

        # Ensure scheduler is ready
        self._get_scheduler()

        # --- LIST ---
        if any(w in lower for w in ("list", "show", "what reminders", "my reminders")):
            return self._list_reminders()

        # --- CANCEL ALL ---
        if "cancel all" in lower or "delete all" in lower:
            return self._cancel_all()

        # --- CANCEL ONE (by number or keyword) ---
        if any(w in lower for w in ("cancel", "delete", "remove")):
            return self._cancel_one(lower)

        # --- CREATE ---
        return await self._create_reminder(text, lower)

    # ------------------------------------------------------------------
    # CRUD helpers
    # ------------------------------------------------------------------

    def _list_reminders(self) -> str:
        try:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT message, trigger_time, cron_expr FROM reminders "
                    "WHERE status = 'pending' ORDER BY trigger_time ASC"
                ).fetchall()
            if not rows:
                return "You have no pending reminders."
            parts = []
            for i, (msg, trigger_str, cron) in enumerate(rows, 1):
                if cron:
                    parts.append(f"{i}. '{msg}' — recurring ({cron})")
                elif trigger_str:
                    try:
                        dt = datetime.fromisoformat(trigger_str)
                        parts.append(
                            f"{i}. '{msg}' — at {dt.strftime('%I:%M %p on %b %d')}"
                        )
                    except ValueError:
                        parts.append(f"{i}. '{msg}'")
            return "Your reminders: " + ". ".join(parts) + "."
        except Exception as e:
            logger.error(f"List reminders failed: {e}")
            return "I couldn't list your reminders right now."

    def _cancel_all(self) -> str:
        try:
            reminder_ids = []
            with self._get_connection() as conn:
                reminder_ids = [
                    row[0]
                    for row in conn.execute(
                        "SELECT id FROM reminders WHERE status = 'pending'"
                    ).fetchall()
                ]
                cur = conn.execute(
                    "UPDATE reminders SET status = 'cancelled' WHERE status = 'pending'"
                )
                count = cur.rowcount

            # Unschedule only affected jobs
            if self._scheduler:
                for rid in reminder_ids:
                    self._scheduler.cancel(name=rid)

            return f"Cancelled {count} reminder{'s' if count != 1 else ''}."
        except Exception as e:
            logger.error(f"Cancel all failed: {e}")
            return "I couldn't cancel your reminders."

    def _cancel_one(self, text: str) -> str:
        """Cancel by index ('cancel reminder 2') or keyword match."""
        try:
            with self._get_connection() as conn:
                rows = conn.execute(
                    "SELECT id, message FROM reminders WHERE status = 'pending' "
                    "ORDER BY trigger_time ASC"
                ).fetchall()

            if not rows:
                return "You have no pending reminders to cancel."

            # Try numeric index first
            m = re.search(r"\b(\d+)\b", text)
            if m:
                idx = int(m.group(1)) - 1
                if 0 <= idx < len(rows):
                    rid, msg = rows[idx]
                    return self._delete_by_id(rid, msg)
                return f"I don't have a reminder number {m.group(1)}."

            # Try fuzzy keyword match — cancel the first one whose message matches
            from difflib import get_close_matches

            messages = [r[1].lower() for r in rows]
            words = [
                w
                for w in text.split()
                if w not in ("cancel", "delete", "remove", "reminder")
            ]
            query = " ".join(words).strip()
            if query:
                matches = get_close_matches(query, messages, n=1, cutoff=0.4)
                if matches:
                    idx = messages.index(matches[0])
                    rid, msg = rows[idx]
                    return self._delete_by_id(rid, msg)

            return (
                "Which reminder? Say 'cancel reminder 1' or 'cancel all reminders'. "
                + self._list_reminders()
            )
        except Exception as e:
            logger.error(f"Cancel one failed: {e}")
            return "I couldn't cancel that reminder."

    def _delete_by_id(self, rid: str, msg: str) -> str:
        with self._get_connection() as conn:
            conn.execute(
                "UPDATE reminders SET status = 'cancelled' WHERE id = ?", (rid,)
            )
        if self._scheduler:
            try:
                self._scheduler.cancel(name=rid)
            except Exception:
                pass
        return f"Cancelled reminder: '{msg}'."

    _NUMBER_WORDS = {
        "zero": 0,
        "oh": 0,
        "one": 1,
        "two": 2,
        "three": 3,
        "four": 4,
        "five": 5,
        "six": 6,
        "seven": 7,
        "eight": 8,
        "nine": 9,
        "ten": 10,
        "eleven": 11,
        "twelve": 12,
        "thirteen": 13,
        "fourteen": 14,
        "fifteen": 15,
        "sixteen": 16,
        "seventeen": 17,
        "eighteen": 18,
        "nineteen": 19,
        "twenty": 20,
        "thirty": 30,
        "forty": 40,
        "fifty": 50,
    }

    _DURATION_RE = re.compile(
        r"\bin\s+"
        r"(?:(?P<amount>\d+(?:\.\d+)?|an?|half\s+an?|half|"
        r"[a-z]+(?:[\s-][a-z]+)?)\s+)?"
        r"(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?)\b",
        re.IGNORECASE,
    )

    _MERIDIEM_RE = re.compile(r"(?<![a-z])([ap])\.?\s?m\.?(?![a-z])")

    @classmethod
    def _word_number(cls, token: str) -> int | None:
        """Turn 'seven', 'twenty five' or '45' into a number."""
        token = (token or "").strip().lower().replace("-", " ")
        if not token:
            return None
        if token.isdigit():
            return int(token)
        parts = token.split()
        if len(parts) <= 2 and all(part in cls._NUMBER_WORDS for part in parts):
            return sum(cls._NUMBER_WORDS[part] for part in parts)
        return None

    @classmethod
    def _find_meridiem(cls, phrase: str) -> str | None:
        """Find am/pm, including 'in the morning' style hints."""
        lowered = (phrase or "").lower()
        match = cls._MERIDIEM_RE.search(lowered)
        if match:
            return match.group(1)
        if "morning" in lowered:
            return "a"
        if any(word in lowered for word in ("afternoon", "evening", "night")):
            return "p"
        return None

    @staticmethod
    def _apply_meridiem(hour: int, meridiem: str | None) -> int:
        if meridiem == "p" and hour < 12:
            return hour + 12
        if meridiem == "a" and hour == 12:
            return 0
        return hour

    @classmethod
    def _parse_clock(cls, phrase: str) -> tuple[int, int, int] | None:
        """Parse the text after 'at' into (hour24, minute, characters used).

        Understands '1:30', '1.30pm', '130', 'seven', 'seven thirty',
        'quarter past seven', 'quarter to seven' and 'half past seven'.
        Minute may be negative for 'quarter to', so the caller can subtract.
        """
        text = (phrase or "").strip().lower()
        if not text:
            return None

        match = re.match(
            r"(quarter|half)\s+(to|past|after)\s+([a-z0-9]+)"
            r"\s*(?P<mer>[ap]\.?\s?m\.?)?",
            text,
        )
        if match:
            kind, direction, hour_token = match.group(1), match.group(2), match.group(3)
            hour = cls._word_number(hour_token)
            if hour is None or not 1 <= hour <= 12:
                return None
            meridiem = match.group("mer") or cls._find_meridiem(text[match.end() :])
            hour = cls._apply_meridiem(hour, (meridiem or "")[:1])
            minutes = -15 if kind == "quarter" and direction == "to" else None
            if minutes is None:
                minutes = 15 if kind == "quarter" else 30
            return hour, minutes, match.end()

        match = re.match(r"(\d{3,4})(?![:\d])\s*(?P<mer>[ap]\.?\s?m\.?)?", text)
        if match:
            raw = match.group(1)
            hour, minute = int(raw[:-2]), int(raw[-2:])
            meridiem = match.group("mer") or cls._find_meridiem(text[match.end() :])
            hour = cls._apply_meridiem(hour, (meridiem or "")[:1])
            if hour > 23 or minute > 59:
                return None
            return hour, minute, match.end()

        match = re.match(
            r"(\d{1,2})(?:[:.](\d{2}))?\s*(?P<mer>[ap]\.?\s?m\.?)?", text
        )
        if match:
            hour = int(match.group(1))
            minute = int(match.group(2) or 0)
            meridiem = match.group("mer") or cls._find_meridiem(text[match.end() :])
            hour = cls._apply_meridiem(hour, (meridiem or "")[:1])
            if hour > 23 or minute > 59:
                return None
            return hour, minute, match.end()

        match = re.match(r"([a-z]+)(?:\s+([a-z]+))?", text)
        if not match:
            return None

        first = match.group(1)
        second = match.group(2)
        meridiem = None
        if second in {"am", "pm"}:
            meridiem, second = second, None
        consumed = match.end()

        if first in {"noon", "midnight"}:
            hour = 12 if first == "noon" else 0
            minute = 0
            meridiem = meridiem or ("p" if first == "noon" else None)
        else:
            hour = cls._word_number(first)
            if hour is None:
                return None
            minute = 0
            if second:
                parsed_minute = cls._word_number(second)
                if parsed_minute is None:
                    # Not a minute ("seven o'clock") — leave it untouched.
                    consumed = match.start(2)
                else:
                    minute = parsed_minute

        meridiem = meridiem or cls._find_meridiem(text[consumed:])
        hour = cls._apply_meridiem(hour, (meridiem or "")[:1])
        if hour > 23 or minute > 59:
            return None
        return hour, minute, consumed

    @classmethod
    def _clock_span(cls, text: str) -> tuple[int, int] | None:
        """Location of the recognised clock phrase, so it can be stripped."""
        lowered = text.lower()
        for match in re.finditer(r"\bat\b", lowered):
            remainder = lowered[match.end() :]
            stripped = remainder.lstrip()
            parsed = cls._parse_clock(stripped)
            if parsed is None:
                continue
            offset = len(remainder) - len(stripped)
            return match.start(), match.end() + offset + parsed[2]
        return None

    @classmethod
    def _parse_absolute_time(
        cls, text: str, now: datetime | None = None
    ) -> datetime | None:
        """Parse 'at 1:30', 'at 1.30pm', 'at 130', 'at quarter to seven'.

        Dictated times arrive in many shapes, so digits, word numbers and
        clock idioms are all accepted. Without am/pm the next occurrence wins.
        """
        now = now or datetime.now()
        lowered = (text or "").lower()

        match = re.search(r"\bat\b", lowered)
        if not match:
            return None
        parsed = cls._parse_clock(lowered[match.end() :])
        if parsed is None:
            return None

        hour, minute = parsed[0], parsed[1]
        day_offset = 1 if "tomorrow" in lowered else 0
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        candidate = midnight + timedelta(
            days=day_offset, hours=hour, minutes=minute
        )
        if day_offset == 0 and candidate <= now:
            candidate += timedelta(days=1)
        return candidate

    @classmethod
    def _duration_amount(cls, raw: str | None) -> float | None:
        if not raw:
            return 1
        token = raw.strip().lower().replace("-", " ")
        if token in {"a", "an"}:
            return 1
        if token in {"half", "half a", "half an"}:
            return 0.5
        number = cls._word_number(token)
        return float(number) if number is not None else None

    async def _create_reminder(self, original_text: str, text: str) -> str:
        """Parse time expression and create a new reminder."""
        wants_calendar_sync = self._wants_calendar_sync(text)

        # --- Recurring ---
        cron_expr: str | None = None
        if "every day" in text or "daily" in text:
            cron_expr = "0 9 * * *"  # default 9am
            absolute = self._parse_absolute_time(text)
            if absolute is not None:
                cron_expr = f"{absolute.minute} {absolute.hour} * * *"

        # --- Duration (in 5 minutes / in twenty minutes / in half an hour) ---
        duration = 0.0
        duration_spans: list[tuple[int, int]] = []
        for match in self._DURATION_RE.finditer(original_text):
            amount = self._duration_amount(match.group("amount"))
            if not amount:
                continue
            unit = match.group("unit").lower()
            multiplier = (
                3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1
            )
            duration += amount * multiplier
            duration_spans.append((match.start(), match.end()))

        if duration == 0:
            match = re.search(
                r"(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b",
                original_text,
                re.IGNORECASE,
            )
            if match:
                unit = match.group(2).lower()
                multiplier = (
                    3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1
                )
                duration = int(match.group(1)) * multiplier
                duration_spans.append((match.start(), match.end()))

        # --- Extract message ---
        # Strip the time phrases first; otherwise "remind me to stretch at
        # quarter to seven" keeps the clock words inside the reminder text.
        message_source = original_text
        spans = list(duration_spans)
        clock_span = self._clock_span(original_text)
        if clock_span:
            spans.append(clock_span)
        for start, end in sorted(spans, reverse=True):
            message_source = message_source[:start] + " " + message_source[end:]

        message = "Time's up!"
        m_msg = re.search(
            r"(?:to|that|for)\s+(.+?)(?:\s+in\s+\d|\s+at\s+\d|$)",
            message_source,
            flags=re.IGNORECASE,
        )
        if m_msg:
            message = m_msg.group(1).strip().rstrip(".")
        elif re.search(r"(?:about|for)\s+(.+)$", message_source, flags=re.IGNORECASE):
            message = (
                re.search(r"(?:about|for)\s+(.+)$", message_source, flags=re.IGNORECASE)
                .group(1)
                .strip()
            )
        message = re.sub(
            r"\s+(?:tomorrow|today|tonight)$", "", message, flags=re.IGNORECASE
        ).strip()
        message = self._strip_calendar_markers(message)

        cid = str(uuid.uuid4())

        if cron_expr:
            with self._get_connection() as conn:
                conn.execute(
                    "INSERT INTO reminders (id, message, cron_expr) VALUES (?, ?, ?)",
                    (cid, message, cron_expr),
                )
            if self._scheduler:
                self._scheduler.schedule_cron(
                    cid, cron_expr, lambda: self._trigger_alert(message, cid)
                )
            calendar_note = ""
            if wants_calendar_sync:
                try:
                    mins, hour = [int(x) for x in cron_expr.split()[:2]]
                    now_local = datetime.now().astimezone()
                    first_start = now_local.replace(
                        hour=hour, minute=mins, second=0, microsecond=0
                    )
                    if first_start <= now_local:
                        first_start += timedelta(days=1)
                    ok, sync_msg = await asyncio.to_thread(
                        self._calendar_create_event_sync,
                        message,
                        first_start,
                        self._calendar_default_duration,
                        True,
                    )
                    calendar_note = (
                        " Added to Google Calendar."
                        if ok
                        else f" Calendar sync skipped ({sync_msg})."
                    )
                except Exception as e:
                    logger.warning(f"Recurring calendar sync failed: {e}")
                    calendar_note = " Calendar sync skipped."
            return f"Got it! I'll remind you to {message} every day.{calendar_note}"

        if duration > 0:
            trigger_time = datetime.now() + timedelta(seconds=duration)
            with self._get_connection() as conn:
                conn.execute(
                    "INSERT INTO reminders (id, message, trigger_time) VALUES (?, ?, ?)",
                    (cid, message, trigger_time.isoformat()),
                )
            if self._scheduler:
                self._scheduler.schedule_once(
                    cid, trigger_time, lambda: self._trigger_alert(message, cid)
                )
            time_str = trigger_time.strftime("%I:%M %p")
            mins = int(duration) // 60
            secs = int(duration) % 60
            human = (
                f"{mins} minute{'s' if mins != 1 else ''}"
                if mins
                else f"{secs} second{'s' if secs != 1 else ''}"
            )
            calendar_note = ""
            if wants_calendar_sync:
                ok, sync_msg = await asyncio.to_thread(
                    self._calendar_create_event_sync,
                    message,
                    trigger_time,
                    self._calendar_default_duration,
                    False,
                )
                calendar_note = (
                    " Added to Google Calendar."
                    if ok
                    else f" Calendar sync skipped ({sync_msg})."
                )
            return f"Reminder set! I'll remind you to {message} in {human} (at {time_str}).{calendar_note}"

        absolute_time = self._parse_absolute_time(original_text)
        if absolute_time is not None:
            with self._get_connection() as conn:
                conn.execute(
                    "INSERT INTO reminders (id, message, trigger_time) VALUES (?, ?, ?)",
                    (cid, message, absolute_time.isoformat()),
                )
            if self._scheduler:
                self._scheduler.schedule_once(
                    cid, absolute_time, lambda: self._trigger_alert(message, cid)
                )
            calendar_note = ""
            if wants_calendar_sync:
                ok, sync_msg = await asyncio.to_thread(
                    self._calendar_create_event_sync,
                    message,
                    absolute_time,
                    self._calendar_default_duration,
                    False,
                )
                calendar_note = (
                    " Added to Google Calendar."
                    if ok
                    else f" Calendar sync skipped ({sync_msg})."
                )
            if absolute_time.date() == datetime.now().date():
                time_str = absolute_time.strftime("%I:%M %p")
            else:
                time_str = absolute_time.strftime("%I:%M %p on %a %b %d")
            return f"Reminder set! I'll remind you to {message} at {time_str}.{calendar_note}"

        return (
            "I didn't quite catch the time. Try:\n"
            "• 'Remind me in 5 minutes to take my pills'\n"
            "• 'Remind me every day at 9am to drink water'"
        )

    def stop(self):
        if self._scheduler:
            self._scheduler.stop()
