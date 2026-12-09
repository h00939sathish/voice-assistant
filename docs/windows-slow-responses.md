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
- [ ] Run the script on Windows
- [ ] Verify `ollama ps` shows `CONTEXT 4096` and a higher GPU share
- [ ] Move the checkout to `C:` (NVMe) if startup speed matters

## Running the fix on Windows

```powershell
cd D:\projects\JARVIS\voice-assistant
git fetch origin feat/glados-personality
New-Item -ItemType Directory -Force scripts\windows | Out-Null
git show origin/feat/glados-personality:scripts/windows/fix_ollama_perf.ps1 |
    Set-Content -Encoding utf8 scripts\windows\fix_ollama_perf.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\windows\fix_ollama_perf.ps1
```

The script rebuilds the model as `<name>-fast` with `num_ctx 4096`, points
`.env` at it (including the `OLLAMA_FAST_MODEL` / `OLLAMA_BIG_MODEL` aliases
when they reference the same model), sets `OLLAMA_VULKAN=false` for the user,
restarts Ollama and prints `ollama ps`.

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

- **Move the checkout off `D:`.** It is a 5400 rpm HDD; imports and the MCP
  skill subprocesses pay for it on every start. Recreate `.venv` after moving —
  virtualenv paths are absolute.
- **Defender exclusions** for the repository and `C:\Users\h0093\.ollama`.
- **Ollama update.** An installer for v0.40.21 is already downloaded under
  `%LOCALAPPDATA%\Ollama\updates_v2`; newer builds ship an sm_86 CUDA runner.
