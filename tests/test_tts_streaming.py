"""Regression tests for streaming TTS playback completion.

edge-tts synthesizes faster than realtime, so the streaming player has most of
the answer buffered when stdin closes.  It must be allowed to drain that buffer;
killing it on a short fixed timeout truncates every long answer.
"""

import asyncio
import time

import assistant.tts as tts_mod
from assistant.tts import TextToSpeech


class _FakeStdin:
    def __init__(self):
        self.closed = False
        self.written = b""

    def write(self, data):
        self.written += data

    def flush(self):
        pass

    def close(self):
        self.closed = True


class _FakePlayer:
    def __init__(self, play_seconds: float = 1.3):
        self.stdin = _FakeStdin()
        self.play_seconds = play_seconds
        self.killed = False
        self.returncode = None
        self._started = time.monotonic()

    def poll(self):
        if self.killed:
            self.returncode = -9
        elif (
            self.returncode is None
            and time.monotonic() - self._started >= self.play_seconds
        ):
            self.returncode = 0
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        deadline = time.monotonic() + (timeout or 0)
        while self.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.returncode


def _wire(monkeypatch, player: _FakePlayer) -> TextToSpeech:
    tts = TextToSpeech()

    async def fake_synth(text: str):
        yield b"fake-mp3"

    monkeypatch.setattr(tts_mod.shutil, "which", lambda name: "/usr/bin/mpv")
    monkeypatch.setattr(tts_mod.subprocess, "Popen", lambda *a, **k: player)
    monkeypatch.setattr(tts, "synthesize_streaming", fake_synth)
    return tts


async def test_streaming_waits_for_player_to_finish(monkeypatch):
    player = _FakePlayer(play_seconds=1.3)
    tts = _wire(monkeypatch, player)

    started = time.monotonic()
    await tts.speak_streaming("hello")
    elapsed = time.monotonic() - started

    assert elapsed >= 1.2, "player was killed before the buffered audio finished"
    assert player.killed is False
    assert tts._player_process is None


async def test_streaming_stop_kills_player_promptly(monkeypatch):
    player = _FakePlayer(play_seconds=10.0)
    tts = _wire(monkeypatch, player)

    task = asyncio.create_task(tts.speak_streaming("hello"))
    await asyncio.sleep(0.1)
    tts.stop()
    await asyncio.wait_for(task, timeout=2.0)

    assert player.killed is True
    assert tts._player_process is None
