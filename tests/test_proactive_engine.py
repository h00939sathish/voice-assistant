import time
from datetime import datetime

from assistant.proactive_engine import ProactiveEngine


def make_engine(tmp_path, **settings):
    engine = ProactiveEngine(state_path=tmp_path / "proactive_state.json")
    engine.settings = {**engine.settings, **settings}
    return engine


def test_startup_grace_blocks_suggestions(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, CHECK_INTERVAL=0)
    monkeypatch.setattr(engine, "_check_battery", lambda: "Battery alert")

    assert engine.check_triggers(time.time()) is None

    engine.started_at -= 10_000
    assert engine.check_triggers(time.time() - 10_000) == "Battery alert"


def test_recent_interaction_silences_suggestions(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, CHECK_INTERVAL=0)
    engine.started_at -= 10_000
    monkeypatch.setattr(engine, "_check_battery", lambda: "Battery alert")

    assert engine.check_triggers(time.time()) is None
    assert engine.check_triggers(time.time() - 10_000) == "Battery alert"


def test_due_briefing_windows(tmp_path):
    engine = make_engine(tmp_path)

    assert engine._due_briefing(datetime(2026, 12, 9, 8, 30)) == "morning"
    assert engine._due_briefing(datetime(2026, 12, 9, 9, 59)) == "morning"
    assert engine._due_briefing(datetime(2026, 12, 9, 10, 0)) is None
    assert engine._due_briefing(datetime(2026, 12, 9, 15, 0)) is None
    assert engine._due_briefing(datetime(2026, 12, 9, 21, 15)) == "evening"
    assert engine._due_briefing(datetime(2026, 12, 9, 22, 59)) == "evening"


def test_briefing_uses_real_date_and_state(tmp_path):
    engine = make_engine(tmp_path)
    when = datetime(2026, 12, 9, 8, 30)

    brief = engine._build_briefing("morning", when)

    assert "Good morning" in brief
    assert "Wednesday, December 9" in brief
    assert "start with" in brief


def test_briefing_cooldown_survives_restart(tmp_path):
    state_path = tmp_path / "proactive_state.json"
    engine = ProactiveEngine(state_path=state_path)
    engine._mark_triggered("morning_briefing")

    reloaded = ProactiveEngine(state_path=state_path)

    assert reloaded._can_trigger("morning_briefing") is False


def test_idle_checkins_are_opt_in(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, CHECK_INTERVAL=0)
    engine.started_at -= 10_000
    monkeypatch.setattr(engine, "_check_battery", lambda: None)
    monkeypatch.setattr(engine, "_check_low_memory", lambda: None)
    monkeypatch.setattr(engine, "_check_briefing", lambda: None)
    monkeypatch.setattr(engine, "_check_idle", lambda last: "Still there?")

    assert engine.check_triggers(time.time() - 10_000) is None

    engine.settings["IDLE_CHECKINS"] = True
    engine.last_check = 0.0
    assert engine.check_triggers(time.time() - 10_000) == "Still there?"
