# Slow replies on Windows — diagnosis and fix

Buddy answers in ~2 s on the Linux machine and in 4–30 s on the Windows one.
The application code is the same; the difference is in how Ollama is allowed to
run the model. This document records the evidence and the fix.

## Evidence

| | Linux (reference) | Windows |
|---|---|---|
| Model | `buddy-qwen4b` | `jarvis-4b` |
| Weights | `sha256:79e28ec…` | `sha256:79e28ec…` (identical) |
| `num_ctx` | **4096** | **32768** |
| Runtime placement | 78% GPU / 22% CPU | lower GPU share |
| Warm reply, 3 words | 2.2 s | 4 s |
| Skill loading at startup | ~1 s | 19–39 s |
| Repository disk | NVMe | Toshiba MQ01ABF050, 5400 rpm HDD |

Benchmark on the same RTX 3050 Laptop (4 GB), same weights, only `num_ctx` changed:

| Context | Generation | Prompt eval | GPU share | Model size |
|---|---|---|---|---|
| 4096 | 34.4 tok/s | 62–88 tok/s | 78% | 3.5 GB |
| 32768 | 19.2 tok/s | 38–47 tok/s | 67% | 4.2 GB |

The model has 32 layers, 4 KV heads and head_dim 160, so the KV cache costs
~80 KB per token: 0.33 GB at 4k, 2.6 GB at 32k. The RTX 3050 Laptop exposes
3.2 GiB of usable VRAM, so the 32k cache pushes layers onto the CPU.

A second, independent problem in `%LOCALAPPDATA%\Ollama\server.log`:

```
skipping CUDA device — compute capability not in compiled architectures
device="NVIDIA GeForce RTX 3050 Laptop GPU" cc=860 archs="[750 890 1000 1200]"
```

Ollama 0.30.5's CUDA v13 runner has no sm_86 build. A CUDA v12 runner is also
present (`libdirs=ollama,cuda_v12`) and it offloaded 33/33 layers in the
November log, so this is not always fatal — but the Vulkan fallback misdetects
the 3050 as an integrated GPU (`compute=0.0`) and drops it.

## Fix checklist

- [x] Reproduce and quantify the context-window cost on the reference machine
- [x] Make LLM timeouts configurable so a slow box is not cut off at 12 s
- [x] Add `scripts/windows/fix_ollama_perf.ps1` (rebuild model at 4k, update `.env`)
- [x] Document the HDD move and Defender exclusions
- [x] Create `jarvis-4b-fast` (4096) and point the `.env` at it, offline from Linux
- [x] Verify the new tag with Ollama 0.40.21 against the Windows model store
- [x] Move the checkout to `C:\Users\h0093\Documents\voice-assistant` (NVMe)
- [ ] Restart Ollama on Windows and confirm `ollama ps` shows `CONTEXT 4096`

## Applied from Linux (offline, 2026-12-10)

The Windows disk can be mounted read-write from the Linux side of the dual
boot, so the model tag and `.env` were fixed without booting Windows. No
`ollama create` is needed: a tag is a manifest plus content-addressed blobs, so

1. the params blob of `jarvis-4b` was rewritten with `num_ctx 4096` (everything
   else untouched), hashed with SHA-256 and stored as a new blob;
2. the manifest was copied to `library/jarvis-4b-fast/latest` with the new
   digest and size;
3. the checkout's `.env` was pointed at `jarvis-4b-fast`
   (also the unused `OLLAMA_FAST_MODEL` / `OLLAMA_BIG_MODEL` aliases) and given
   `LLM_CHAT_TIMEOUT=45` / `LLM_TOOL_TIMEOUT=120`.

The tag was then validated against the Windows model store with a temporary
Ollama 0.40.21 server (`OLLAMA_MODELS=<Windows>\.ollama\models`):
`ollama show jarvis-4b-fast --parameters` reports `num_ctx 4096`, and a run
reports `22%/78% CPU/GPU`, `CONTEXT 4096`, `34.7 tok/s` — the same placement as
the Linux reference. The staging weights are identical
(`sha256:79e28ec…`), so nothing was copied or re-downloaded.

Only the Ollama restart and the end-to-end Buddy check still need Windows.

## Running the PowerShell variant instead

```powershell
cd C:\Users\h0093\Documents\voice-assistant
git fetch origin feat/glados-personality
New-Item -ItemType Directory -Force scripts\windows | Out-Null
git show origin/feat/glados-personality:scripts/windows/fix_ollama_perf.ps1 |
    Set-Content -Encoding utf8 scripts\windows\fix_ollama_perf.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\windows\fix_ollama_perf.ps1
```

This is only needed if the offline changes are lost (for example after a fresh
Ollama install) or if you prefer `ollama create`. The script rebuilds the model
as `<name>-fast` with `num_ctx 4096`, points `.env` at it, sets
`OLLAMA_VULKAN=false` for the user, restarts Ollama and prints `ollama ps`.

Note that the Windows desktop app starts Ollama with
`OLLAMA_CONTEXT_LENGTH=16384` in its environment. That value is only a default
for models without a `num_ctx`; the model parameter wins (verified: a 4096 model
still reports `CONTEXT 4096` with 16384 in the server environment).

`LLM_CHAT_TIMEOUT=45` / `LLM_TOOL_TIMEOUT=120` are written to `.env` as well.
They only take effect once this branch is on the Windows checkout; on the old
`master` branch the values are ignored. They matter because the default 12 s
guard can cut off a legitimate reply on a partially offloaded model.

## Expected result

Generation and prefill improve by roughly 1.6–1.8×, which brings a short reply
back to ~2 s. The 4 GB of VRAM is the ceiling: 4096 is the largest context that
still fits mostly on the GPU. Use 8192 only if longer conversations matter more
than speed.

## Secondary fixes

- **Move the checkout off `D:`** — done, it now lives at
  `C:\Users\h0093\Documents\voice-assistant`. The repository is a 5400 rpm HDD;
  imports and the MCP skill subprocesses paid for it on every start. The moved
  `venv` still works (uv venv, base interpreter on `C:`, no absolute project
  paths in site-packages), but re-create it if anything looks stale.
- **Defender exclusions** for the repository and `C:\Users\h0093\.ollama`.
- **Ollama update.** An installer for v0.40.21 is already downloaded under
  `%LOCALAPPDATA%\Ollama\updates_v2`; newer builds ship an sm_86 CUDA runner.
