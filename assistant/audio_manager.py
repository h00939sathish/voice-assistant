"""
Audio Manager - Handles microphone input and speaker output
"""

import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager

import numpy as np
import sounddevice as sd

from assistant.interfaces import IAudioManager

# Add parent to path for config
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import (
    AUDIO_IGNORE_BLUETOOTH_INPUT,
    AUDIO_INPUT_DEVICE,
    CHANNELS,
    CHUNK_SIZE,
    SAMPLE_RATE,
)

logger = logging.getLogger("buddy.audio")


class AudioManager(IAudioManager):
    """Manages audio input/output streams"""

    def __init__(self):
        self.sample_rate = SAMPLE_RATE
        self.channels = CHANNELS
        self.chunk_size = CHUNK_SIZE
        self.device_config = (AUDIO_INPUT_DEVICE or "auto").strip()
        self.auto_input_device = self.device_config.lower() in {"", "auto", "default"}
        self._pipewire_source: str | None = None
        self._active_pipewire_source: str | None = None
        if self.auto_input_device:
            self.input_device = self._current_default_input_device()
            self._pipewire_source = self._select_pipewire_source(
                self._default_pipewire_source()
            )
        elif self._looks_like_pipewire_source(self.device_config):
            self.input_device = self._current_default_input_device()
            self._pipewire_source = self.device_config.removeprefix("pipewire:")
        else:
            self.input_device = self._resolve_input_device(self.device_config)
        self._active_input_device = self.input_device
        self._active_pipewire_source = self._pipewire_source
        self._stream_sample_rate = self.sample_rate
        self._last_device_check = 0.0
        self._device_check_interval = 3.0
        self._device_stability_checks = 2
        self._device_switch_cooldown = 10.0
        self._last_switch_time = 0.0
        self._pending_candidate: tuple[str | None, int | None] | None = None
        self._pending_hits = 0
        self._last_defer_notice: tuple[str, str] | None = None
        self._switch_hold_count = 0
        self._switch_lock = threading.Lock()
        self.audio_queue: queue.Queue = queue.Queue(
            maxsize=0
        )  # Unlimited maxsize, we manage limit manually
        self.is_recording = False
        self._stream: sd.InputStream | None = None
        self._verify_audio_device()

    def _resolve_input_device(self, configured_device: str) -> int | None:
        """Resolve configured input device by numeric index or case-insensitive name match."""
        configured_device = (configured_device or "auto").strip()
        if configured_device.lower() in {"", "auto", "default"}:
            return self._current_default_input_device()

        devices = sd.query_devices()
        if configured_device.isdigit():
            device_index = int(configured_device)
            if device_index >= len(devices):
                raise RuntimeError(
                    f"Configured AUDIO_INPUT_DEVICE index {device_index} does not exist"
                )
            if devices[device_index]["max_input_channels"] <= 0:
                raise RuntimeError(
                    f"Configured AUDIO_INPUT_DEVICE {device_index} is not an input device"
                )
            return device_index

        needle = configured_device.lower()
        matches = [
            index
            for index, device in enumerate(devices)
            if device["max_input_channels"] > 0
            and needle in str(device["name"]).lower()
        ]
        if not matches:
            raise RuntimeError(
                f"No input device matches AUDIO_INPUT_DEVICE='{configured_device}'"
            )
        return matches[0]

    def _current_default_input_device(self) -> int | None:
        """Return the current default input device index, if sounddevice exposes one."""
        default_device = sd.default.device
        if isinstance(default_device, (list, tuple)):
            device_index = default_device[0]
        else:
            device_index = default_device

        if isinstance(device_index, int) and device_index >= 0:
            devices = sd.query_devices()
            if (
                device_index < len(devices)
                and devices[device_index]["max_input_channels"] > 0
            ):
                return device_index

        default_info = sd.query_devices(kind="input")
        default_name = str(default_info.get("name", "")).lower()
        for index, device in enumerate(sd.query_devices()):
            if (
                device["max_input_channels"] > 0
                and str(device["name"]).lower() == default_name
            ):
                return index
        return None

    @staticmethod
    def _looks_like_pipewire_source(value: str) -> bool:
        """True for a PipeWire source name (or the ``pipewire:`` prefix)."""
        value = (value or "").strip().lower()
        return value.startswith(("pipewire:", "alsa_input.", "bluez_input."))

    @staticmethod
    def _is_bluetooth_source(source: str | None) -> bool:
        return bool(source and source.strip().lower().startswith("bluez_input."))

    def _select_pipewire_source(self, source: str | None) -> str | None:
        """Return *source*, unless Bluetooth HFP inputs are configured to be skipped."""
        if (
            AUDIO_IGNORE_BLUETOOTH_INPUT
            and self.auto_input_device
            and self._is_bluetooth_source(source)
        ):
            return None
        return source

    def _default_pipewire_source(self) -> str | None:
        """Name of the source PipeWire currently sends new capture streams to."""
        try:
            result = subprocess.run(
                ["pactl", "get-default-source"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            name = result.stdout.strip() if result.returncode == 0 else ""
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            name = ""

        if name:
            return name

        # Older PipeWire releases only expose it via `pactl info`.
        try:
            info = subprocess.run(
                ["pactl", "info"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
        except (FileNotFoundError, OSError, subprocess.SubprocessError):
            return None
        if info.returncode != 0:
            return None
        for line in info.stdout.splitlines():
            if line.lower().startswith("default source:"):
                candidate = line.split(":", 1)[1].strip()
                if candidate and candidate != "(null)":
                    return candidate
        return None

    def _create_input_stream(self, sample_rate: int | None = None):
        """Open the PortAudio stream, pinned to the selected PipeWire source.

        The ALSA/PipeWire plugin reads PIPEWIRE_NODE when the stream is opened,
        so set it just for that call and restore the previous value.
        """
        rate = int(sample_rate or self.sample_rate)
        blocksize = max(1, int(round(self.chunk_size * rate / self.sample_rate)))
        previous = os.environ.get("PIPEWIRE_NODE")
        if self._pipewire_source:
            os.environ["PIPEWIRE_NODE"] = self._pipewire_source
        try:
            return sd.InputStream(
                samplerate=rate,
                channels=self.channels,
                dtype=np.float32,
                blocksize=blocksize,
                device=self.input_device,
                callback=self._audio_callback,
            )
        finally:
            if previous is None:
                os.environ.pop("PIPEWIRE_NODE", None)
            else:
                os.environ["PIPEWIRE_NODE"] = previous

    def _device_fallback_rates(self) -> list[int]:
        """Candidate sample rates to try if 16 kHz is rejected by the backend."""
        rates: list[int] = []
        try:
            info = (
                sd.query_devices(self.input_device)
                if self.input_device is not None
                else sd.query_devices(kind="input")
            )
            default_rate = int(round(float(info.get("default_samplerate") or 0)))
            if default_rate > 0 and default_rate != self.sample_rate:
                rates.append(default_rate)
        except Exception:
            pass
        for rate in (48000, 44100):
            if rate != self.sample_rate and rate not in rates:
                rates.append(rate)
        return rates

    def _clear_audio_queue(self) -> None:
        """Drop buffered audio, e.g. after switching microphones."""
        while not self.audio_queue.empty():
            try:
                self.audio_queue.get_nowait()
            except queue.Empty:
                break

    def _verify_audio_device(self) -> None:
        """Check that at least one input device is available. Fail fast if not."""
        try:
            devices = sd.query_devices()
            input_devices = [d for d in devices if d["max_input_channels"] > 0]
            if not input_devices:
                raise RuntimeError(
                    "❌ No audio input devices found. "
                    "Please connect a microphone and restart."
                )
            if self._pipewire_source:
                print(
                    f"🎙️ Audio device: {self._pipewire_source} (PipeWire active source)"
                )
                return
            selected = (
                sd.query_devices(self.input_device)
                if self.input_device is not None
                else sd.query_devices(kind="input")
            )
            print(
                f"🎙️ Audio device: {selected['name']} ({selected['max_input_channels']}ch)"
            )
        except RuntimeError:
            raise
        except Exception as e:
            print(f"⚠️ Could not verify audio device: {e}")

    @contextmanager
    def hold_device(self):
        """Keep the current mic pinned while an utterance is actively captured."""
        self._switch_hold_count += 1
        try:
            yield
        finally:
            self._switch_hold_count = max(0, self._switch_hold_count - 1)

    def _log_defer_once(self, reason: str, label: str, message: str) -> None:
        key = (reason, label)
        if self._last_defer_notice != key:
            self._last_defer_notice = key
            logger.info(message)

    def get_input_status(self) -> dict[str, object]:
        """Return live microphone routing, cooldown, and hold state."""
        now = time.monotonic()
        cooldown_remaining = 0.0
        if (
            self._device_check_interval > 0
            and self._last_switch_time > 0
            and now - self._last_switch_time < self._device_switch_cooldown
        ):
            cooldown_remaining = round(
                self._device_switch_cooldown - (now - self._last_switch_time), 2
            )
        return {
            "mode": "auto" if self.auto_input_device else self.device_config,
            "active_source": self._active_pipewire_source,
            "active_device_index": self._active_input_device,
            "sample_rate": self._stream_sample_rate,
            "stream_active": self.is_stream_active,
            "held": self._switch_hold_count > 0,
            "in_cooldown": cooldown_remaining > 0,
            "cooldown_remaining_s": cooldown_remaining,
            "pending_candidate": (
                self._pending_candidate[0] or self._pending_candidate[1]
                if self._pending_candidate is not None
                else None
            ),
            "pending_hits": self._pending_hits,
            "stability_checks_required": self._device_stability_checks,
            "ignore_bluetooth_input": AUDIO_IGNORE_BLUETOOTH_INPUT,
        }

    def _maybe_switch_auto_input_device(self) -> None:
        """Follow the active PipeWire source while Buddy is running.

        PipeWire/WirePlumber moves the default source when a headset connects,
        disconnects, or the user picks another mic. Require the candidate to
        stay stable and stay quiet during active speech capture so transient
        Bluetooth profile switches do not chop off utterances.
        """
        if (
            not self.auto_input_device
            or self._stream is None
            or self._switch_hold_count > 0
        ):
            return
        # get_audio_chunk() runs on several threads; only one may reopen.
        if not self._switch_lock.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if (
                self._device_check_interval > 0
                and now - self._last_device_check < self._device_check_interval
            ):
                return
            self._last_device_check = now

            raw_source = self._default_pipewire_source()
            if (
                AUDIO_IGNORE_BLUETOOTH_INPUT
                and self._is_bluetooth_source(raw_source)
            ):
                self._log_defer_once(
                    "bt_ignored",
                    str(raw_source),
                    f"🎙️ Ignoring Bluetooth mic '{raw_source}' (AUDIO_IGNORE_BLUETOOTH_INPUT=true)",
                )
                return
            source = self._select_pipewire_source(raw_source)
            try:
                current_device = self._current_default_input_device()
            except Exception as exc:
                logger.debug("Could not query default input device: %s", exc)
                return
            source_changed = (
                source is not None and source != self._active_pipewire_source
            )
            device_changed = current_device != self._active_input_device
            if not source_changed and not device_changed:
                self._pending_candidate = None
                self._pending_hits = 0
                self._last_defer_notice = None
                return

            label = str(source or current_device)
            if (
                self._device_check_interval > 0
                and self._last_switch_time > 0
                and now - self._last_switch_time < self._device_switch_cooldown
            ):
                remaining = max(
                    0.0, self._device_switch_cooldown - (now - self._last_switch_time)
                )
                self._log_defer_once(
                    "cooldown",
                    label,
                    f"🎙️ Mic switch to '{label}' deferred (cooldown {remaining:.1f}s remaining)",
                )
                return

            candidate = (source, current_device)
            if self._device_check_interval > 0 and self._device_stability_checks > 1:
                if candidate == self._pending_candidate:
                    self._pending_hits += 1
                else:
                    self._pending_candidate = candidate
                    self._pending_hits = 1
                if self._pending_hits < self._device_stability_checks:
                    self._log_defer_once(
                        "stability",
                        label,
                        f"🎙️ Mic candidate '{label}' detected "
                        f"({self._pending_hits}/{self._device_stability_checks}); confirming stability...",
                    )
                    return

            self._pending_candidate = None
            self._pending_hits = 0
            self._last_defer_notice = None

            if self._switch_hold_count > 0:
                return

            logger.info(
                f"🎙️ Active mic changed: {self._active_pipewire_source or 'default'} "
                f"→ {label}"
            )
            prev_state = (
                self._pipewire_source,
                self._active_pipewire_source,
                self.input_device,
                self._active_input_device,
                self.is_recording,
            )
            self.stop_stream()
            self._pipewire_source = source
            self._active_pipewire_source = source
            self.input_device = current_device
            self._active_input_device = current_device
            self.is_recording = prev_state[4]
            self._clear_audio_queue()
            try:
                self.start_stream(refresh_auto=False)
                self._last_switch_time = now
            except Exception as exc:
                logger.warning(
                    f"🎙️ Failed switching mic ({exc}); restoring previous input"
                )
                (
                    self._pipewire_source,
                    self._active_pipewire_source,
                    self.input_device,
                    self._active_input_device,
                    self.is_recording,
                ) = prev_state
                self.start_stream(refresh_auto=False)
        finally:
            self._switch_lock.release()

    def _audio_callback(self, indata, frames, time, status):
        """Callback for audio stream"""
        if status:
            print(f"Audio status: {status}")
        if self.is_recording:
            # Buffer overflow protection: drop oldest if queue too large (limit to ~2s)
            if self.audio_queue.qsize() > 60:
                try:
                    self.audio_queue.get_nowait()
                except queue.Empty:
                    pass
            samples = indata[:, 0]
            if self._stream_sample_rate != self.sample_rate and len(samples) > 1:
                target_len = max(
                    1,
                    int(
                        round(
                            len(samples)
                            * self.sample_rate
                            / self._stream_sample_rate
                        )
                    ),
                )
                x_old = np.linspace(0.0, 1.0, num=len(samples), endpoint=False)
                x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
                samples = np.interp(x_new, x_old, samples)
            # Convert to int16 for compatibility
            audio_data = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
            try:
                self.audio_queue.put_nowait(audio_data.tobytes())
            except queue.Full:
                pass

    def start_stream(self, refresh_auto: bool = True):
        """Start the audio input stream"""
        if self._stream is not None:
            return

        if self.auto_input_device and refresh_auto:
            source = self._select_pipewire_source(self._default_pipewire_source())
            if source is not None:
                self._pipewire_source = source
            self.input_device = self._current_default_input_device()
            self._active_pipewire_source = self._pipewire_source
        self._active_input_device = self.input_device

        stream = None
        opened_rate = self.sample_rate
        last_error: Exception | None = None

        try:
            stream = self._create_input_stream(self.sample_rate)
        except Exception as e:
            last_error = e
            if self._pipewire_source:
                logger.warning(
                    f"🎙️ Could not open '{self._pipewire_source}' ({e}); "
                    "falling back to the system default input"
                )
                self._pipewire_source = None
                self._active_pipewire_source = None
                try:
                    stream = self._create_input_stream(self.sample_rate)
                except Exception as e2:
                    last_error = e2

        if stream is None:
            for rate in self._device_fallback_rates():
                try:
                    stream = self._create_input_stream(rate)
                    opened_rate = rate
                    logger.warning(
                        f"🎙️ Input rejected {self.sample_rate} Hz; opened at {rate} Hz and resampling"
                    )
                    break
                except Exception as e_rate:
                    last_error = e_rate

        if stream is None:
            assert last_error is not None
            raise last_error

        self._stream_sample_rate = opened_rate
        self._stream = stream
        self._stream.start()
        logger.info("🎤 Audio stream started")

    def stop_stream(self):
        """Stop the audio input stream"""
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None
            logger.info("🎤 Audio stream stopped")

    def start_recording(self):
        """Start recording audio to queue"""
        self.is_recording = True
        # Clear any old audio
        self._clear_audio_queue()

    def stop_recording(self):
        """Stop recording audio"""
        self.is_recording = False

    @property
    def is_stream_active(self) -> bool:
        """Check if the audio input stream is currently active."""
        return self._stream is not None and self._stream.active

    def get_audio_chunk(self, timeout: float = 0.02) -> bytes | None:
        """Get an audio chunk from the queue (20ms timeout for low wake-word latency)"""
        self._maybe_switch_auto_input_device()
        try:
            return self.audio_queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def get_audio_stream(self) -> Generator[bytes, None, None]:
        """Generator that yields audio chunks"""
        while self.is_recording:
            chunk = self.get_audio_chunk()
            if chunk:
                yield chunk

    @staticmethod
    def play_audio(audio_data: np.ndarray, sample_rate: int = 24000):
        """Play audio through speakers"""
        sd.play(audio_data, sample_rate)
        sd.wait()

    @staticmethod
    def play_file(filepath: str):
        """Play an audio file"""
        import wave

        with wave.open(filepath, "rb") as wf:
            data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
            sd.play(data, wf.getframerate())
            sd.wait()


# Test function
def test_audio():
    """Test audio recording"""
    print("Testing audio for 3 seconds...")
    manager = AudioManager()
    manager.start_stream()
    manager.start_recording()

    import time

    chunks = []
    start = time.time()
    while time.time() - start < 3:
        chunk = manager.get_audio_chunk()
        if chunk:
            chunks.append(chunk)

    manager.stop_recording()
    manager.stop_stream()

    total_bytes = sum(len(c) for c in chunks)
    print(f"✅ Recorded {len(chunks)} chunks, {total_bytes} bytes")


if __name__ == "__main__":
    test_audio()
