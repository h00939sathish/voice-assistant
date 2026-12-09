"""Reminder parsing tests, focused on dictated absolute times."""

import sqlite3
from datetime import datetime

import pytest

import skills.reminder_skill as reminder_module


@pytest.fixture
def skill(tmp_path, monkeypatch):
    monkeypatch.setattr(reminder_module, "_DB_PATH", tmp_path / "reminders.db")
    return reminder_module.ReminderSkill()


@pytest.mark.parametrize(
    ("text", "hour", "minute"),
    [
        ("remind me at 1.30pm", 13, 30),
        ("remind me at 1:30", 1, 30),
        ("remind me at 130", 1, 30),
        ("remind me at 9am", 9, 0),
        ("remind me at 23:30", 23, 30),
        ("remind me at 12pm", 12, 0),
    ],
)
def test_parse_absolute_time_forms(text, hour, minute):
    now = datetime(2026, 12, 9, 0, 15)

    result = reminder_module.ReminderSkill._parse_absolute_time(text, now=now)

    assert result is not None
    assert (result.hour, result.minute) == (hour, minute)
    assert result > now


@pytest.mark.asyncio
async def test_create_reminder_with_dotted_time(skill):
    text = "Remind me to go to sleep at 1.30pm"

    response = await skill._create_reminder(text, text.lower())

    assert "Reminder set" in response
    assert "01:30 PM" in response
    with sqlite3.connect(skill.db_path) as conn:
        message, trigger = conn.execute(
            "SELECT message, trigger_time FROM reminders"
        ).fetchone()
    assert message == "go to sleep"
    assert datetime.fromisoformat(trigger).strftime("%H:%M") == "13:30"


@pytest.mark.asyncio
async def test_recurring_reminder_uses_dotted_time(skill):
    text = "Remind me every day at 1.30pm to stretch"

    response = await skill._create_reminder(text, text.lower())

    assert "every day" in response
    with sqlite3.connect(skill.db_path) as conn:
        cron = conn.execute("SELECT cron_expr FROM reminders").fetchone()[0]
    assert cron == "30 13 * * *"
