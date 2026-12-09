# Buddy - Voice Assistant

A local-first Python voice assistant with wake word detection, multi-provider LLM routing, MCP tools, and a sarcastic, mood-driven character layer. Runs on Windows and on Linux (Omarchy / Hyprland).

## AI Assistants: Start Here

**For any AI working on this project:**
```powershell
.\briefing.ps1
```
This provides recent changes, project status, and development context. Full guide: `AI_SESSION_GUIDE.md`

## Features

- 🎤 **Wake Word Detection** - "Hey Jarvis" using openWakeWord
- 🗣️ **VAD-based Listening** - Silero VAD detects when you stop speaking
- 🧠 **Multi-provider LLM Router** - 9 providers (Ollama, LM Studio, Groq, NVIDIA, Gemini, OpenRouter, OpenCode, FreeLLMAPI, Antigravity ACP) with automatic fallback chain
- 🔊 **Streaming TTS Cascade** - ElevenLabs → edge-tts → Piper → pyttsx3 offline fallback
- 🛡️ **Authority Gate** - risk-level approval for tool execution with a SQLite audit trail
- 🔌 **MCP Client + Server** - tools over stdio with dynamic tool discovery
- ✋ **Barge-in** - interrupt speech mid-response by talking over it
- 💬 **Character Layer** - GLaDOS-inspired persona: PAD mood model, silent `[emotion:...]` stage directions that tint the orb, proactive remarks in character, and a constitution that bounds the snark
- 🖥️ **Desktop Control** - launch/focus/close/maximize windows, type text, clipboard, screenshots, notifications, volume and media keys (Hyprland on Linux)
- 📊 **System Monitor** - CPU, RAM, battery, disk and network at a glance
- 🔎 **Screen Reading** - OCR for "what's on my screen" and "find X on screen"
- 🧠 **Memory + Reminders** - persistent facts, search, timers and one-off reminders
- 🌐 **Web, News and Weather** - DuckDuckGo search (headless Chromium), Google News RSS headlines, current conditions and short forecasts

Google Calendar and Spotify work when their credentials are configured; without them Buddy says so instead of failing silently.

## Prerequisites

1. **Python 3.10+**
2. **Ollama** (for local LLM):
   ```bash
   # Install from https://ollama.ai
   ollama pull phi4-mini:latest
   ollama pull qwen3.5:4b-q4_K_M
   ollama serve
   ```
3. **Gemini API Key** (for online fallback)

## Installation

```bash
cd C:\Users\h0093\Documents\voice-assistant
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
```

## Configuration

### Environment Variables

```env
# LLM Settings
GEMINI_API_KEY=your_api_key_here
OLLAMA_MODELS=phi4-mini:latest,qwen3.5:4b-q4_K_M
OLLAMA_DISABLE_THINKING=true  # skip thinking traces; required for voice latency
WHISPER_MODEL=base
LLM_PRIORITY_MODE=local_first  # local_first | cloud_first | online_only

# Wake Word (0.3-0.7, higher = fewer false positives)
WAKE_WORD_STARTUP_ENABLED=false
WAKE_WORD_THRESHOLD=0.5
WAKE_WORD_CONSECUTIVE_HITS=2
WAKE_WORD_COOLDOWN_MS=2000
WAKE_WORD_LOG_SCORES=false
WAKE_WORD_SCORE_LOG_INTERVAL_MS=1000
AUDIO_INPUT_DEVICE=auto  # follows the system default mic, or pin one by index/name/pipewire:<source>

# VAD (0.3-0.9, higher = less sensitive to background noise)
VAD_THRESHOLD=0.6
SILENCE_DURATION_MS=2000

# Character (0.0-1.0; the constitution clamps out-of-range values)
PERSONALITY_SNARK_LEVEL=0.7
PERSONALITY_VERBOSITY=0.35
PERSONALITY_FORMALITY=0.15
PERSONALITY_TECHNICAL_DEPTH=0.5
# Mood survives restarts; point elsewhere or empty the value to disable
PERSONALITY_STATE_PATH=~/.local/state/buddy/personality.json
```

### Configuration Tuning

| Variable | Default | Range | Description |
|----------|---------|-------|-------------|
| `AUDIO_INPUT_DEVICE` | auto | auto/index/name/pipewire:&lt;source&gt; | Follows the active system mic while running; on Linux this tracks PipeWire's default source and reopens within ~2 s |
| `WAKE_WORD_STARTUP_ENABLED` | false | true/false | Starts continuous wake-word mode instead of push-to-talk |
| `WAKE_WORD_THRESHOLD` | 0.5 | 0.3-0.7 | Higher = fewer false wake-ups |
| `WAKE_WORD_CONSECUTIVE_HITS` | 2 | 1-3 | Consecutive detections required |
| `WAKE_WORD_COOLDOWN_MS` | 2000 | 500-5000 | Cooldown between detections |
| `WAKE_WORD_LOG_SCORES` | false | true/false | Prints wake model scores for calibration |
| `WAKE_WORD_SCORE_LOG_INTERVAL_MS` | 1000 | 250-5000 | Score logging interval |
| `VAD_THRESHOLD` | 0.6 | 0.3-0.9 | Higher = less sensitive to noise |
| `SILENCE_DURATION_MS` | 2000 | 500-5000 | Silent duration to stop listening |
| `LLM_PRIORITY_MODE` | local_first | local_first/cloud_first/online_only | LLM preference order |
| `PERSONALITY_SNARK_LEVEL` | 0.7 | 0.3-1.0 | How far the character leans into the persona |
| `PERSONALITY_VERBOSITY` | 0.35 | 0.0-1.0 | Response length target; low keeps replies terse |
| `PERSONALITY_FORMALITY` | 0.15 | 0.0-0.7 | Registers the character avoids slang |
| `PERSONALITY_TECHNICAL_DEPTH` | 0.5 | 0.0-1.0 | How much technical detail it volunteers |
| `PERSONALITY_STATE_PATH` | `~/.local/state/buddy/personality.json` | path/empty | Where mood is persisted; empty = memory only |

## Usage

```bash
python main.py
```

Say "Hey Jarvis" to activate, speak your question, and wait for the response!

## Architecture

Windows-only desktop app (`python main.py`). Voice pipeline, in-process:

```
mic → openWakeWord ("Hey Jarvis")
    → faster-whisper STT
    → LLMRouter (9 providers with fallback chain)
    → SkillRouter / MCP tools (dynamic tool discovery)
    → AuthorityGate (risk levels + SQLite audit trail)
    → streaming TTS cascade (ElevenLabs → edge-tts → Piper → pyttsx3)
    → speakers
```

State machine:

```
IDLE → WAKE (ding) → LISTENING (VAD) → PROCESSING → SPEAKING (barge-in supported)
  ↑                                                          ↓
  └──────────────────────────────────────────────────────────┘
```

Runtime surfaces (all started by `main.py`):

- **FastAPI control plane** on `http://127.0.0.1:8765` (uvicorn thread; override with `BUDDY_API_PORT`)
- **Flask dashboard** on `http://127.0.0.1:5050` — live SSE streams at `/stream` and `/api/metrics/stream`
- **PyQt6 orb overlay** + pystray system tray
- **SQLite memory** — conversation history plus long-term memory with sqlite-vec vector search

## Personal Stability Scripts

Use these for reliable daily usage:

```powershell
# Quick local checks (no network calls)
.\health_check.ps1

# Deep checks (API keys + MCP connectivity)
.\health_check.ps1 -Deep

# Skip audio hardware checks (for testing without mic)
.\health_check.ps1 -NoAudio

# Skip LLM checks (for offline testing)
.\health_check.ps1 -NoLLM

# Start Buddy with health gate (recommended)
.\run.ps1

# Validate startup path only (no assistant launch)
.\run.ps1 -DryRun

# Start Buddy without preflight checks
.\run.ps1 -SkipHealthCheck

# Skip specific health checks
.\run.ps1 -NoAudio -NoLLM  # Skip audio and LLM checks

# Quiet mode (less output)
.\run.ps1 -Quiet

# Runtime smoke test (mic + wake word + STT + TTS + skill routing)
.\venv\Scripts\python.exe .\runtime_smoke_test.py

# Create timestamped backup into .\assistant_backups (includes data and env files)
.\backup_data.ps1

# Keep only the latest 7 backups
.\backup_data.ps1 -Keep 7

# Project briefing for new AI sessions
.\briefing.ps1
```

## Linux (Omarchy / Hyprland)

Buddy also runs on Arch + Hyprland. The Windows path is untouched; Linux uses
`assistant/platform/hyprland.py` for apps, windows, typing, clipboard,
screenshots, notifications, volume and media.

```bash
# one-time setup (Python 3.12 venv)
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-linux.txt

# preflight: audio, ollama model, wake word, TTS, desktop tools
.venv/bin/python scripts/doctor.py

# run with the orb, no system tray (Wayland has no tray host)
.venv/bin/python main.py --no-tray

# run without any UI
.venv/bin/python main.py --headless
```

- The orb runs through XWayland so it can position itself. A Hyprland rule in
  `~/.config/hypr/buddy.lua` keeps it floating, pinned and out of focus.
- `systemctl --user enable --now buddy` starts it with the graphical session
  (`~/.config/systemd/user/buddy.service`).
- `SUPER + ALT + J` triggers a listening turn (`~/.local/bin/buddy-wake`); the
  “hey jarvis” wake word works hands-free.
- Add `OLLAMA_MODELS=buddy-qwen4b`, `OLLAMA_DISABLE_THINKING=true` and
  `WHISPER_DEVICE=cpu` to `.env` for the local Qwen setup.
- Desktop automation details and phase notes:
  [`docs/plans/2026-12-07-linux-port.md`](docs/plans/2026-12-07-linux-port.md).

### Antigravity hybrid brain (optional)

Buddy can use an Antigravity subscription as a second brain while keeping Qwen
local for fast turns and every desktop action.

```bash
# 1. sign in once (browser flow)
agy

# 2. enable the hybrid route in .env
AGY_ENABLED=true
AGY_MODE=complex          # complex | always | off
AGY_THOUGHT_LEVEL=low     # low | medium | high
```

- `AGY_MODE=complex` sends complex, answer-only questions (why/explain/how,
  comparisons) to Antigravity first and falls back to Qwen. `always` sends every
  answer-only turn there; `off` disables it.
- Desktop and tool commands never go to Antigravity. Buddy still executes those
  through its local skill router and Authority Gate.
- On first use Buddy writes its persona to
  `~/.gemini/config/agents/buddy/agent.md` and opens an ACP session with
  `agy acp --agent buddy`. The session is kept warm after startup, so measured
  turn latency is roughly 2.5-4 s instead of paying process startup each time.
- A complex turn costs Antigravity quota; run `agy usage` to check the weekly
  and five-hour limits. If Antigravity is signed out or fails, Buddy pauses it
  and answers with Qwen instead.
- This uses the supported ACP interface. Do not wrap `agy --print` or reuse its
  OAuth credentials from another application.

### Logs

- Daily file log: `logs/buddy_YYYYMMDD.log` (the name is fixed when the
  process starts, so a run past midnight keeps writing to that day's file).
- Service output: `journalctl --user -u buddy -f`.
- Companion MCP autostart history: `logs/jarvis-companion-autostart.log`.

## Limitations

- **Windows-first** — Windows extras (system tray, `keyboard` hotkeys, UIA
  automation) are Windows-only. Linux uses the Hyprland backend instead; the
  system tray is skipped and the orb runs under XWayland.
- Dashboard Memory panel currently shows only the configured user name; projects/recent/pinned are placeholders (`dashboard/app.py` `/api/memory`).
- Dashboard Active Model panel's context/latency/token stats are not wired yet (shown as "—").
- Piper TTS is skipped unless `PIPER_VOICE_PATH` (and Piper config) are set in `.env`.
