from assistant import audio_manager


class FakeDefault:
    def __init__(self, input_device=1, output_device=4):
        self.device = [input_device, output_device]


class FakeStream:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.active = False
        self.closed = False

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True


class FakeSoundDevice:
    def __init__(self):
        self.default = FakeDefault()
        self.streams = []
        self.devices = [
            {"name": "Speaker", "max_input_channels": 0},
            {"name": "Microphone Array", "max_input_channels": 4},
            {"name": "Headset (Airdopes 800)", "max_input_channels": 1},
        ]

    def query_devices(self, device=None, kind=None):
        if kind == "input":
            return self.devices[self.default.device[0]]
        if device is not None:
            return self.devices[device]
        return self.devices

    def InputStream(self, **kwargs):
        stream = FakeStream(**kwargs)
        self.streams.append(stream)
        return stream


def make_manager(monkeypatch, device_config):
    fake_sd = FakeSoundDevice()
    monkeypatch.setattr(audio_manager, "sd", fake_sd)
    monkeypatch.setattr(audio_manager, "AUDIO_INPUT_DEVICE", device_config)
    # These tests cover the PortAudio default-device fallback; PipeWire is
    # exercised separately below.
    monkeypatch.setattr(
        audio_manager.AudioManager, "_default_pipewire_source", lambda self: None
    )
    return audio_manager.AudioManager(), fake_sd


def test_auto_uses_current_default_input(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")

    manager.start_stream()

    assert manager.input_device == 1
    assert fake_sd.streams[-1].kwargs["device"] == 1


def test_auto_switches_when_default_input_changes(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")
    manager._device_check_interval = 0
    manager.start_stream()
    manager.start_recording()

    fake_sd.default.device[0] = 2
    manager.get_audio_chunk(timeout=0.001)

    assert manager.input_device == 2
    assert manager._active_input_device == 2
    assert fake_sd.streams[-1].kwargs["device"] == 2
    assert manager.is_recording is True


def test_named_input_device_remains_pinned(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "Airdopes")
    manager.start_stream()

    fake_sd.default.device[0] = 1
    manager._device_check_interval = 0
    manager.get_audio_chunk(timeout=0.001)

    assert manager.input_device == 2
    assert fake_sd.streams[-1].kwargs["device"] == 2


def test_index_input_device_remains_pinned(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "1")

    manager.start_stream()

    assert manager.input_device == 1
    assert fake_sd.streams[-1].kwargs["device"] == 1


def test_auto_follows_active_pipewire_source(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")
    active = {"name": "alsa_input.pci-0000_00_1f.3.HiFi__Mic1__source"}
    monkeypatch.setattr(
        audio_manager.AudioManager,
        "_default_pipewire_source",
        lambda self: active["name"],
    )
    manager._device_check_interval = 0
    manager.start_stream()

    assert manager._pipewire_source == active["name"]

    active["name"] = "bluez_input.90_A0_BE_F9_B7_47"
    manager.get_audio_chunk(timeout=0.001)

    assert manager._pipewire_source == active["name"]
    assert fake_sd.streams[-1].active is True
    assert manager.is_recording is False


def test_auto_switch_requires_stability_and_respects_cooldown(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")
    active = {"name": "alsa_input.usb-1"}
    monkeypatch.setattr(
        audio_manager.AudioManager,
        "_default_pipewire_source",
        lambda self: active["name"],
    )
    now = {"t": 100.0}
    monkeypatch.setattr(audio_manager.time, "monotonic", lambda: now["t"])
    manager._device_check_interval = 3.0
    manager._device_stability_checks = 2
    manager._device_switch_cooldown = 10.0

    manager.start_stream()
    assert len(fake_sd.streams) == 1

    # Single transient blip -> no switch
    now["t"] = 104.0
    active["name"] = "bluez_input.90_A0_BE_F9_B7_47"
    manager.get_audio_chunk(timeout=0.001)
    assert manager._pipewire_source == "alsa_input.usb-1"
    assert len(fake_sd.streams) == 1

    # Reverts before second check -> still no switch
    now["t"] = 108.0
    active["name"] = "alsa_input.usb-1"
    manager.get_audio_chunk(timeout=0.001)
    assert manager._pipewire_source == "alsa_input.usb-1"
    assert len(fake_sd.streams) == 1

    # Persistent change over 2 checks -> switches
    now["t"] = 112.0
    active["name"] = "bluez_input.90_A0_BE_F9_B7_47"
    manager.get_audio_chunk(timeout=0.001)
    assert manager._pipewire_source == "alsa_input.usb-1"
    now["t"] = 116.0
    manager.get_audio_chunk(timeout=0.001)
    assert manager._pipewire_source == "bluez_input.90_A0_BE_F9_B7_47"
    assert len(fake_sd.streams) == 2

    # Immediate flip inside cooldown -> ignored until cooldown passes, and reported in status/logs
    now["t"] = 120.0
    active["name"] = "alsa_input.usb-1"
    manager.get_audio_chunk(timeout=0.001)
    assert manager._pipewire_source == "bluez_input.90_A0_BE_F9_B7_47"
    assert len(fake_sd.streams) == 2

    status = manager.get_input_status()
    assert status["in_cooldown"] is True
    assert status["cooldown_remaining_s"] == 6.0
    assert status["active_source"] == "bluez_input.90_A0_BE_F9_B7_47"


def test_hold_device_prevents_mid_utterance_switch(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")
    manager._device_check_interval = 0
    manager.start_stream()
    manager.start_recording()

    with manager.hold_device():
        fake_sd.default.device[0] = 2
        manager.get_audio_chunk(timeout=0.001)
        assert manager.input_device == 1
        assert len(fake_sd.streams) == 1

    manager.get_audio_chunk(timeout=0.001)
    assert manager.input_device == 2
    assert len(fake_sd.streams) == 2


def test_start_stream_falls_back_from_invalid_sample_rate_and_resamples(monkeypatch):
    import numpy as np

    manager, fake_sd = make_manager(monkeypatch, "auto")
    fake_sd.devices[1]["default_samplerate"] = 48000
    orig_input_stream = fake_sd.InputStream

    def guarded_input_stream(**kwargs):
        if kwargs["samplerate"] == 16000:
            raise RuntimeError("Error opening InputStream: Invalid sample rate [PaErrorCode -9997]")
        return orig_input_stream(**kwargs)

    monkeypatch.setattr(fake_sd, "InputStream", guarded_input_stream)

    manager.start_stream()
    manager.start_recording()

    assert manager._stream_sample_rate == 48000
    assert fake_sd.streams[-1].kwargs["samplerate"] == 48000
    assert fake_sd.streams[-1].kwargs["blocksize"] == 3840

    indata = np.zeros((3840, 1), dtype=np.float32)
    manager._audio_callback(indata, 3840, None, None)
    chunk = manager.audio_queue.get_nowait()
    assert len(chunk) == 1280 * 2


def test_switch_failure_restores_previous_stream(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")
    manager._device_check_interval = 0
    manager.start_stream()
    manager.start_recording()

    orig_input_stream = fake_sd.InputStream

    def fail_on_device_2(**kwargs):
        if kwargs["device"] == 2:
            raise RuntimeError("Invalid sample rate [PaErrorCode -9997]")
        return orig_input_stream(**kwargs)

    monkeypatch.setattr(fake_sd, "InputStream", fail_on_device_2)
    fake_sd.default.device[0] = 2

    manager.get_audio_chunk(timeout=0.001)
    assert manager.input_device == 1
    assert manager.is_stream_active is True
    assert manager.is_recording is True


def test_ignore_bluetooth_input_keeps_wired_mic(monkeypatch):
    monkeypatch.setattr(audio_manager, "AUDIO_IGNORE_BLUETOOTH_INPUT", True)
    manager, fake_sd = make_manager(monkeypatch, "auto")
    active = {"name": "alsa_input.usb-1"}
    monkeypatch.setattr(
        audio_manager.AudioManager,
        "_default_pipewire_source",
        lambda self: active["name"],
    )
    manager._device_check_interval = 0
    manager.start_stream()

    active["name"] = "bluez_input.90_A0_BE_F9_B7_47"
    manager.get_audio_chunk(timeout=0.001)

    assert manager._pipewire_source == "alsa_input.usb-1"
    assert len(fake_sd.streams) == 1


def test_auto_switch_survives_device_query_error_on_unplug(monkeypatch):
    manager, fake_sd = make_manager(monkeypatch, "auto")
    manager._device_check_interval = 0
    manager.start_stream()

    def raise_portaudio_error():
        raise RuntimeError("Error querying device -1")

    monkeypatch.setattr(manager, "_current_default_input_device", raise_portaudio_error)

    assert manager.get_audio_chunk(timeout=0.001) is None
    assert manager.is_stream_active is True
