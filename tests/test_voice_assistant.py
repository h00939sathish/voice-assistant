"""
Integration tests for the VoiceAssistant pipeline.
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from assistant.events import EventBus, ResponseEvent, StateChangeEvent
from assistant.interfaces import IAudioManager, ILLMProvider, ISTTProvider, ITTSProvider
from assistant.skill_router import SkillRouter
from assistant.state_machine import AssistantState
from main import VoiceAssistant


def test_aliases_only_rewrite_exact_commands():
    assistant = VoiceAssistant.__new__(VoiceAssistant)

    assert assistant._apply_aliases("remind me") == "create reminder"
    assert (
        assistant._apply_aliases("Remind me to go to sleep at 1.30pm")
        == "Remind me to go to sleep at 1.30pm"
    )
    assert assistant._apply_aliases("what time is the meeting") == "what time is the meeting"


def test_voice_assistant_creates_default_memory_when_not_injected():
    audio = MagicMock(spec=IAudioManager)
    stt = MagicMock(spec=ISTTProvider)
    tts = MagicMock(spec=ITTSProvider)
    llm = MagicMock(spec=ILLMProvider)
    skill_router = MagicMock(spec=SkillRouter)

    assistant = VoiceAssistant(
        audio=audio,
        stt=stt,
        tts=tts,
        llm=llm,
        skill_router=skill_router,
        event_bus=EventBus(persist=False),
    )

    assert assistant.memory is not None
    assert assistant.long_term_memory is not None


@pytest.mark.asyncio
async def test_assistant_speech_to_response_pipeline():
    """
    Verify the full pipeline:
    STT Transcribe -> Skill/LLM Process -> TTS Speak -> Event Emit
    """
    # 1. Setup Mocks manually to avoid Container resolution edge cases in tests
    audio = MagicMock(spec=IAudioManager)
    stt = MagicMock(spec=ISTTProvider)
    tts = MagicMock(spec=ITTSProvider)
    llm = MagicMock(spec=ILLMProvider)
    bus = EventBus()

    # Configure Mocks
    stt.transcribe.return_value = ("hello mock", 0.99)
    stt.load_models = MagicMock()

    # EXPLICIT ASYNC MOCKS
    llm.chat = AsyncMock(return_value="Mocked LLM Response")
    tts.speak_streaming = AsyncMock()
    tts.stop = MagicMock()

    # Mock SkillRouter
    skill_router = MagicMock(spec=SkillRouter)
    skill_router.route = AsyncMock(return_value=None)  # Force LLM fallback
    skill_router.load_skills = MagicMock()

    # 2. Initialize Assistant
    assistant = VoiceAssistant(
        audio=audio, stt=stt, tts=tts, llm=llm, skill_router=skill_router, event_bus=bus
    )
    # Real assistants are IDLE once their loop starts; STARTING only covers
    # construction. Mirror that here so the transition guard is exercised the
    # way production uses it.
    assistant._transition(AssistantState.IDLE)

    # 3. Setup event tracking
    received_events = []
    bus.subscribe(StateChangeEvent, lambda e: received_events.append(e))
    bus.subscribe(ResponseEvent, lambda e: received_events.append(e))

    # 4. Act: Trigger speech processing
    audio_bytes = b"fake audio"
    await assistant._process_speech(audio_bytes)

    # Wait for async event handlers to finish
    await asyncio.sleep(0.1)

    # 5. Assert
    # Verify STT was called
    stt.transcribe.assert_called_once_with(audio_bytes)

    # Verify LLM was called (since SkillRouter returned None)
    llm.chat.assert_called_once()

    # Verify TTS was called with LLM response
    tts.speak_streaming.assert_called_once_with("Mocked LLM Response")

    # Verify Events
    assert any(
        isinstance(e, ResponseEvent) and e.text == "Mocked LLM Response"
        for e in received_events
    )
    assert any(
        isinstance(e, StateChangeEvent) and e.new_state == "SPEAKING"
        for e in received_events
    )
    assert any(
        isinstance(e, StateChangeEvent) and e.new_state == "IDLE"
        for e in received_events
    )


def _bare_assistant() -> VoiceAssistant:
    audio = MagicMock(spec=IAudioManager)
    stt = MagicMock(spec=ISTTProvider)
    tts = MagicMock(spec=ITTSProvider)
    llm = MagicMock(spec=ILLMProvider)
    llm.chat = AsyncMock(return_value="ok")
    skill_router = MagicMock(spec=SkillRouter)
    skill_router.route = AsyncMock(return_value="ok")
    return VoiceAssistant(
        audio=audio,
        stt=stt,
        tts=tts,
        llm=llm,
        skill_router=skill_router,
        event_bus=EventBus(persist=False),
    )


def test_strip_wake_phrase_drops_leading_wake_words():
    assistant = _bare_assistant()

    assert assistant._strip_wake_phrase("Hey Jarvis, open foot") == "open foot"
    assert (
        assistant._strip_wake_phrase("Okay Buddy: what time is it") == "what time is it"
    )
    assert assistant._strip_wake_phrase("open foot") == "open foot"
    # A bare wake phrase must not become an empty command.
    assert assistant._strip_wake_phrase("Hey Jarvis") == "Hey Jarvis"


@pytest.mark.asyncio
async def test_voice_turn_strips_wake_phrase_before_routing():
    assistant = _bare_assistant()

    await assistant._handle_user_text(
        "Hey Jarvis, what is my volume", confidence=0.42, source="voice"
    )

    routed_text = assistant.skill_router.route.await_args.args[0]
    assert routed_text == "what is my volume"


def test_in_session_voice_uses_relaxed_confidence_threshold():
    from config import MIN_COMMAND_CONFIDENCE, MIN_COMMAND_CONFIDENCE_IN_SESSION

    assistant = _bare_assistant()

    assistant._in_session = False
    assert assistant._confidence_threshold() == MIN_COMMAND_CONFIDENCE

    assistant._in_session = True
    assert assistant._confidence_threshold() == MIN_COMMAND_CONFIDENCE_IN_SESSION


@pytest.mark.asyncio
async def test_proactive_suggestion_opens_a_listening_window():
    assistant = _bare_assistant()
    assistant._transition(AssistantState.IDLE)
    assistant._wake_word_enabled = False
    engine = MagicMock()
    engine.check_triggers.return_value = "Your battery is low."
    engine.settings = {"LISTEN_AFTER_SUGGESTION": True}
    assistant.proactive_engine = engine

    await assistant._process_state()

    assert assistant.state == AssistantState.LISTENING
    assert assistant._proactive_listen_deadline is not None
    assert assistant.tts.speak_streaming.await_count == 1


@pytest.mark.asyncio
async def test_proactive_listen_window_returns_to_idle_on_silence():
    assistant = _bare_assistant()
    assistant._transition(AssistantState.IDLE)
    assistant._transition(AssistantState.LISTENING)
    assistant._proactive_listen_deadline = time.time() - 1
    assistant.stt.listen_with_vad.return_value = None

    await assistant._process_state()

    assert assistant.state == AssistantState.IDLE
    assert assistant._proactive_listen_deadline is None


@pytest.mark.asyncio
async def test_hands_free_wake_word_starts_active_session():
    assistant = _bare_assistant()
    assistant._transition(AssistantState.IDLE)
    assistant._wake_word_enabled = True
    assistant.audio.is_recording = True
    assistant.audio.get_audio_chunk.return_value = b"\x00" * 2560
    assistant.wake_detector = MagicMock()
    assistant.wake_detector.process_audio.return_value = True

    await assistant._process_state()

    assert assistant._in_session is True
    assert assistant.state == AssistantState.LISTENING
