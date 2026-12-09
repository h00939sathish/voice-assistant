"""Whisper startup must not depend on the HuggingFace Hub being reachable.

The model is normally cached; faster-whisper's default path still performs an
online revision check, which blocked Buddy's whole preload sequence (and thus
skill/MCP registration) when the Hub resolved to an unreachable IPv6 address.
"""

import silero_vad

import assistant.stt as stt_mod
from assistant.stt import SpeechToText


class _FakeWhisperModel:
    def __init__(self, calls, fail_local=False):
        self.calls = calls
        self.fail_local = fail_local

    def __call__(self, model, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("local_files_only") and self.fail_local:
            raise RuntimeError("model is not in the local cache")
        return object()


def _patch(monkeypatch, calls, fail_local=False):
    monkeypatch.setattr(stt_mod, "WhisperModel", _FakeWhisperModel(calls, fail_local))
    monkeypatch.setattr(silero_vad, "load_silero_vad", lambda onnx=False: object())


def test_load_models_uses_local_cache_first(monkeypatch):
    calls = []
    _patch(monkeypatch, calls)

    stt = SpeechToText()
    stt.load_models()

    assert len(calls) == 1
    assert calls[0]["local_files_only"] is True
    assert stt._is_loaded is True


def test_load_models_falls_back_to_download_when_not_cached(monkeypatch):
    calls = []
    _patch(monkeypatch, calls, fail_local=True)

    stt = SpeechToText()
    stt.load_models()

    assert len(calls) == 2
    assert calls[0]["local_files_only"] is True
    assert "local_files_only" not in calls[1]
    assert stt.whisper_model is not None
