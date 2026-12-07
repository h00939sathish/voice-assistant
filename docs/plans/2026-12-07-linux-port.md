# Linux port plan — Buddy on Omarchy / Hyprland

Status: approved for M1 (voice loop), not started
Date: 2026-12-07
Target machine: i5-13420H, 15 GB RAM, RTX 3050 Laptop (4 GB VRAM), Arch + Hyprland (Wayland)

## Goal

Run Buddy natively on this laptop with the existing personality layer and the
local `buddy-qwen4b` model, without breaking the Windows build.

## Non-goals

- Changing the voice (explicit user request).
- Rewriting skills or the LLM router.
- Redesigning the dashboard.
- Replacing the Windows automation stack with a cross-platform framework.

## Findings — what actually blocks Linux today

Measured on this machine, not assumed.

| Area | Finding | Severity |
|---|---|---|
| Venv | `.venv` is Python 3.12 **test-only**: no torch, faster-whisper, openwakeword, PyQt6, PIL, pystray, pyperclip | blocker |
| `assistant/app_controller.py` | top-level `pyautogui`, `comtypes`, `pycaw` — none exist on Linux | blocker (import) |
| `assistant/app_scanner.py` | top-level `winreg` | blocker (import) |
| `skills/computer_use_skill.py` | top-level `pyautogui`, imports `uia_utils` | blocker (import) |
| `gui/tray.py` | top-level `winreg` | blocker (import) |
| `start_buddy.py` | top-level `winreg`, does nothing outside Windows | dead code on Linux |
| `main.py` | unconditionally builds `OrbOverlay()` (PyQt6) and exits if `gui.tray` is unavailable | blocker (runtime) |
| Hotkey | `keyboard` needs root access to `/dev/input`; not viable under Wayland | design change |
| Screenshots | `PIL.ImageGrab` is X11/Win only; native Wayland needs `grim` | design change |
| Clipboard | `pyperclip` needs xclip/xsel; Wayland needs `wl-copy`/`wl-paste` | design change |
| UIA tree | Windows UI Automation has no 1:1 Linux equivalent (AT-SPI is the closest) | feature gap |
| TTS | `pyttsx3` needs espeak-ng (missing); `piper` not installed; `edge-tts` is online but voice-identical across OS | decision |
| Wake word | openWakeWord `hey_jarvis` — works on Linux, no change needed | OK |
| Audio | PipeWire present; `sounddevice` sees 19 devices, default input = `pipewire`, mic array available | OK |
| GPU | ollama holds ~2.7 GB of 4 GB VRAM; whisper on CUDA would contend | decision |
| Tooling | present: `hyprctl`, `grim`, `slurp`, `wtype`, `wl-copy`, `wl-paste`, `notify-send`, `brightnessctl`, `wpctl`, `pactl`, `socat`, `jq`. Missing: `ydotool`, `playerctl`, espeak-ng, piper | install |

Python: system is 3.14.10, project venv is 3.12.16. **Keep 3.12** — torch,
ctranslate2 and faster-whisper wheels are reliable there; 3.14 support is still uneven.

## Target architecture

Add one seam — a desktop backend — and stop importing OS modules at module scope.

```
main.py  ──►  UIRunner (Qt orb | Null UI)
   │
   ├── VoiceAssistant loop (audio → VAD → STT → router → TTS)   [unchanged logic]
   ├── SkillRouter / skills                                    [use backend]
   └── assistant/platform/  ◄── the new seam
         ├── base.py        DesktopBackend protocol + WindowInfo/capabilities
         ├── __init__.py    get_backend(): chooses by OS, env override
         ├── windows.py     adapter over existing app_controller/app_scanner/uia
         └── hyprland.py    hyprctl + wtype + grim + wl-clipboard + notify-send
```

```python
class DesktopBackend(Protocol):
    name: str

    def open_app(self, name: str) -> bool: ...
    def list_windows(self) -> list[WindowInfo]: ...
    def focus_window(self, match: str) -> bool: ...
    def close_window(self, match: str) -> bool: ...
    def move_window(self, match: str, workspace: int) -> bool: ...

    def type_text(self, text: str) -> bool: ...
    def press_keys(self, combo: str) -> bool: ...
    def click(self, x: int, y: int, button: str = "left") -> bool: ...

    def screenshot(self, region: tuple | None = None) -> bytes: ...   # PNG
    def clipboard_get(self) -> str: ...
    def clipboard_set(self, text: str) -> bool: ...
    def notify(self, title: str, body: str) -> bool: ...
    def media(self, action: str) -> bool: ...                         # play/pause/next
    def volume(self, delta: int) -> bool: ...
    def capabilities(self) -> set[str]: ...                           # for skill gating
```

Rules:

1. No module under `assistant/` or `skills/` may import a Windows-only package at
   module scope. Lazy import inside the function, or behind the backend.
2. `main.py` must import cleanly without PyQt6.
3. Skills check `backend.capabilities()` and report "not supported on this desktop"
   instead of crashing.
4. Windows behavior stays byte-for-byte: `platform/windows.py` delegates to the
   existing code paths, which keep their current tests.

## Status (2026-12-07)

All five phases are implemented and live on this laptop (`feat/glados-personality`).

- **Phase 0** — `requirements-linux.txt`, `scripts/doctor.py` (28 checks),
  venv deps installed, wake models downloaded, pacman: `ydotool`, `playerctl`,
  `espeak-ng`.
- **Phase 1** — Windows imports guarded; `tests/test_linux_imports.py`.
- **Phase 2** — `--headless`, `HeadlessUI`, `POST /api/wake`; voice round trip
  verified end to end.
- **Phase 3** — `assistant/platform/` Hyprland backend; `computer_use`,
  clipboard and app scanner use it. Live-tested: launch/focus/close/type,
  screenshot, notifications, volume, clipboard. Hyprland 0.57 uses Lua
  dispatcher expressions (`hl.dsp.*`); legacy dispatchers kept as fallback.
  `ydotoold` runs as a system unit with `/run/ydotoold.socket`.
- **Phase 4** — Orb runs through XWayland (`QT_QPA_PLATFORM=xcb`), window class
  and title `BuddyOrb`, pinned/floating/no-focus via
  `~/.config/hypr/buddy.lua`. Tray skipped (`--no-tray`).
- **Phase 5** — `~/.config/systemd/user/buddy.service` (graphical-session,
  restarts on failure), `~/.local/bin/buddy-wake`, binding
  `SUPER + ALT + J` in `~/.config/hypr/bindings.lua`.

## Phases

### Phase 0 — Environment (½ evening)

- Create `requirements-linux.txt` (or PEP 508 markers in `pyproject.toml`):
  `pytorch`, `faster-whisper`, `openwakeword`, `silero-vad`, `sounddevice`,
  `edge-tts`, `piper-tts`, `PyQt6`, `Pillow`, `flask`, `fastapi`, `uvicorn`,
  `sqlite-vec`, `python-dotenv`, `rapidfuzz`; Windows-only packages behind
  `; sys_platform == "win32"`.
- Install into the 3.12 venv; `torch` CPU build (see risk 4).
- `scripts/doctor.py`: checks python version, audio devices, ollama, model,
  wake model, TTS engine, backend tools. Prints PASS/FAIL per line.
- Acceptance: `python scripts/doctor.py` all green; `pytest` still 380 passed.

### Phase 1 — Import safety (1 evening)

- Move Windows imports behind lazy imports in `app_controller`, `app_scanner`,
  `computer_use_skill`, `uia_utils`, `desktop_agent/*`.
- Guard `gui/tray.py` with `sys.platform == "win32"` and make `main.py` tolerate
  its absence (already partly done).
- Make `start_buddy.py` Windows-only or move to `scripts/windows/`.
- New test `tests/test_linux_imports.py`: on Linux, import every module in
  `assistant/` and `skills/`, assert no ImportError.
- Acceptance: `python -c "import main"` works on Omarchy without PyQt6;
  skill loader logs warnings for unsupported skills, never crashes.

### Phase 2 — Headless voice loop (1–2 evenings) ← first usable milestone

- Add `--headless` to `cli_parser.py`.
- Introduce `NullOrb` (same 5 methods used by `main.py`: `start`, `set_state`,
  `set_audio_level`, `set_emotion_tint`, `stop`) and skip tray in headless mode.
- Wake paths: wake word, plus HTTP (`POST /api/wake` if present, otherwise add it)
  so a Hyprland binding can trigger listening.
- TTS selection: `edge-tts` primary (`TTS_VOICE` unchanged, `en-US-AriaNeural`),
  `piper` offline fallback once a voice is installed.
- Acceptance:
  - Say "hey jarvis, what time is it" → spoken answer.
  - `hyprctl dispatch exec "curl -s -X POST localhost:8765/api/wake"` starts a turn.
  - Latency budget: wake <0.3 s, STT <1.5 s, first LLM token <1.5 s, TTS start <1 s.

### Phase 3 — Desktop backend (2–3 evenings)

- Build `assistant/platform/` per the protocol above.
- Hyprland implementation:
  - apps: parse `.desktop` files (`/usr/share/applications`, `~/.local/share/applications`),
    launch with `hyprctl dispatch exec -- <argv>`
  - windows: `hyprctl clients -j`, focus/close/move via `dispatch`
  - typing: `wtype -`; key combos: `wtype -M ctrl -k ...` (ydotool only for mouse)
  - clipboard: `wl-copy` / `wl-paste`
  - screenshot: `grim` (full), `grim -g "$(slurp)"` (region), per-window geometry
    from `hyprctl clients`
  - notifications: `notify-send`; volume: `wpctl`; media: `playerctl` (install)
- Refactor `computer_use_skill`, `clipboard_skill`, `desktop_agent/*`,
  `api_server` desktop endpoints to call the backend.
- Backend contract tests with a fake `hyprctl`/`wtype` on `PATH` — deterministic,
  no live compositor needed.
- Acceptance: open/focus/type/screenshot/clipboard via skills on Omarchy;
  existing Windows tests unchanged.

### Phase 4 — UI surfaces (1–2 evenings, optional)

- **Orb**: run the existing PyQt6 overlay under XWayland (`QT_QPA_PLATFORM=xcb`)
  with Hyprland window rules: float, pin, no focus, top-right. Wayland-native
  layer-shell is not available through PyQt6; a Quickshell widget is the
  long-term option, not v1.
- **Tray**: skip on Wayland. Replace with Hyprland keybinds and an optional bar
  indicator later.
- **Dashboard**: unchanged, `127.0.0.1:5050`.

### Phase 5 — Packaging & autostart (½–1 evening)

- `~/.config/systemd/user/buddy.service` (headless, `Restart=on-failure`),
  `buddy-dashboard.service` optional.
- Hyprland binds in `~/.config/hypr/bindings.lua` (Lua config):
  `SUPER + ALT + J` → wake (`~/.local/bin/buddy-wake`). Wake word stays
  hands-free; no separate toggle binding.
- Doc update in README; PKGBUILD in `omarchy-pkgs` only if it becomes permanent.

## Risks and decisions

1. **Wayland input.** No global input API. `wtype` covers typing and key combos;
   mouse automation needs `ydotool` + `ydotoold` (uinput permission). Mitigation:
   prefer Hyprland dispatchers, degrade mouse-heavy skills with a clear message.
2. **UIA tree.** AT-SPI (`pyatspi`) is the only analogue and is heavy/fragile.
   Mitigation: v1 computer-use = screenshots + Hyprland window ops; AT-SPI later.
3. **TTS voice.** `edge-tts` keeps the exact current voice but needs network.
   Offline Piper voice (`en_GB-alan-medium`) sounds different — per your request,
   the voice is not being changed, so edge-tts stays primary.
4. **VRAM.** 2.7 GB model + KV cache leaves ~1.2 GB. Whisper on CUDA is risky;
   plan is whisper `tiny`/`base` int8 on CPU (fast enough for push-to-talk) and
   GPU reserved for the LLM.
5. **Python 3.14 vs 3.12.** Stay on 3.12 venv.
6. **PyQt6 transparency/positioning on Wayland.** XWayland + Hyprland rules is
   the pragmatic path; native layer-shell is a later project.
7. **`keyboard` hotkey.** Requires root on Linux; replaced by HTTP wake endpoint
   + compositor bind.

## Test strategy

- Existing 380 tests must stay green throughout.
- `tests/test_linux_imports.py` — import matrix (catches the class of bug that
  blocks this port).
- `tests/test_platform_backend.py` — protocol contract run against a fake
  `hyprctl`/`wtype`/`grim` shim; same contract later runs against the Windows
  adapter with mocks.
- `scripts/smoke_linux.sh` — manual acceptance: record 3 s, transcribe, ask the
  model, synthesize, list windows, screenshot.
- CI: add an `ubuntu-latest` job that runs the suite; Hyprland-specific tests use
  shims, so no compositor needed.

## Estimate

| Milestone | Scope | Evenings |
|---|---|---|
| M1 | Headless voice loop works on Omarchy | 2–3 |
| M2 | Desktop control via skills | 2–3 |
| M3 | Orb + autostart + docs | 1–2 |
| Total | | 6–8 |

## Decisions (2026-12-07)

1. **Scope**: all five phases delivered on Omarchy; Windows behavior preserved
   through `assistant/platform/windows.py` and guarded imports.
2. **Orb**: XWayland with Hyprland window rules (class/title `BuddyOrb`).
   Quickshell stays the long-term Wayland-native option.
3. **TTS**: edge-tts primary (keeps `en-US-AriaNeural`, the current voice) with
   Piper as the offline fallback. Voice unchanged, per the original request.
4. **Hyprland 0.57**: dispatchers are Lua expressions (`hl.dsp.exec_cmd`,
   `hl.dsp.window.close`, `hl.dsp.focus`); the backend falls back to the legacy
   string syntax on older releases.

## Hybrid brain (2026-12-07)

Buddy keeps `buddy-qwen4b` as the default for fast voice turns and desktop
actions, and adds Antigravity through its supported ACP interface
(`agy acp --agent buddy`).

- `AGY_MODE=complex` routes complex, answer-only questions to Antigravity and
  falls back to Qwen. `always` routes every answer-only turn there; `off`
  disables the integration.
- Desktop/tool commands are never sent to Antigravity; they stay on the local
  skill router and Authority Gate.
- Buddy generates its persona into
  `~/.gemini/config/agents/buddy/agent.md`; the ACP session is kept warm and
  denial-by-default handles any unexpected tool permission request.
- Measured on this laptop: session warmup ~3 s, subsequent turns ~2.5-4 s,
  versus ~11 s for a cold `agy --print` process per turn.
- This uses ACP, not `agy --print` wrappers or OAuth credential reuse.
