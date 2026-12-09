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
        ("remind me at seven", 7, 0),
        ("remind me at seven thirty pm", 19, 30),
        ("remind me at seven in the evening", 19, 0),
        ("remind me at quarter past seven", 7, 15),
        ("remind me at quarter to seven", 6, 45),
        ("remind me at half past six", 6, 30),
        ("remind me at noon", 12, 0),
    ],
)
def test_parse_absolute_time_forms(text, hour, minute):
    now = datetime(2026, 12, 9, 0, 15)

    result = reminder_module.ReminderSkill._parse_absolute_time(text, now=now)

    assert result is not None
    assert (result.hour, result.minute) == (hour, minute)
    assert result > now


def test_tomorrow_moves_the_reminder_to_the_next_day():
    now = datetime(2026, 12, 9, 10, 0)

    result = reminder_module.ReminderSkill._parse_absolute_time(
        "remind me tomorrow at 9am", now=now
    )

    assert result == datetime(2026, 12, 10, 9, 0)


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected_message", "expected_minutes"),
    [
        ("remind me in twenty minutes to stretch", "stretch", 20),
        ("remind me in half an hour to stretch", "stretch", 30),
        ("remind me in an hour to stretch", "stretch", 60),
        ("remind me to stretch in twenty five minutes", "stretch", 25),
    ],
)
async def test_word_durations_are_understood(
    skill, text, expected_message, expected_minutes
):
    before = datetime.now()

    response = await skill._create_reminder(text, text.lower())

    assert "Reminder set" in response
    with sqlite3.connect(skill.db_path) as conn:
        message, trigger = conn.execute(
            "SELECT message, trigger_time FROM reminders"
        ).fetchone()
    assert message == expected_message
    delta_minutes = (datetime.fromisoformat(trigger) - before).total_seconds() / 60
    assert expected_minutes - 1 <= delta_minutes <= expected_minutes + 1


@pytest.mark.asyncio
async def test_clock_idiom_is_not_left_in_the_message(skill):
    text = "Remind me to stretch at quarter to seven"

    response = await skill._create_reminder(text, text.lower())

    assert "Reminder set" in response
    assert "quarter" not in response.lower()
    assert "to stretch at" in response
    with sqlite3.connect(skill.db_path) as conn:
        message, trigger = conn.execute(
            "SELECT message, trigger_time FROM reminders"
        ).fetchone()
    assert message == "stretch"
    assert datetime.fromisoformat(trigger).minute == 45


@pytest.mark.asyncio
async def test_tomorrow_reminder_is_stored_for_the_next_day(skill):
    text = "Remind me tomorrow at 9am to call mom"

    response = await skill._create_reminder(text, text.lower())

    assert "call mom" in response
    assert " on " in response
    with sqlite3.connect(skill.db_path) as conn:
        message, trigger = conn.execute(
            "SELECT message, trigger_time FROM reminders"
        ).fetchone()
    assert message == "call mom"
    assert datetime.fromisoformat(trigger).date() > datetime.now().date()
