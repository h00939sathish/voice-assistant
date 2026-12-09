<#
.SYNOPSIS
    Rebuild the local Ollama model with a context window that fits the GPU.

.DESCRIPTION
    Buddy is slow on Windows because the model is built with num_ctx 32768.
    The KV cache for 32k tokens is ~2.6 GB; together with the 2.5 GB of weights
    it no longer fits in the 3.2 GiB of usable VRAM on a 4 GB laptop GPU, so
    Ollama moves layers to the CPU. Rebuilding the same weights with a 4096
    token context keeps the model mostly on the GPU.

    The script:
      1. reads the model name from .env (OLLAMA_MODELS),
      2. creates "<model>-fast" from the same weights with num_ctx 4096,
      3. points .env at the new model and raises the LLM timeouts,
      4. disables the Vulkan backend (it misdetects the RTX 3050 as integrated),
      5. restarts Ollama and warms the model so `ollama ps` is meaningful.

.PARAMETER NumCtx
    Context window for the rebuilt model. 4096 is the sweet spot for 4 GB of
    VRAM; 8192 costs ~0.66 GB of KV cache and is the practical maximum.

.PARAMETER Model
    Model to rebuild. Defaults to the first entry of OLLAMA_MODELS in .env.

.PARAMETER VerifyOnly
    Print the current configuration and `ollama ps` without changing anything.

.PARAMETER NoRestart
    Do not stop/start the Ollama processes after rebuilding the model.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\fix_ollama_perf.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\fix_ollama_perf.ps1 -NumCtx 8192
#>
[CmdletBinding()]
param(
    [int]$NumCtx = 4096,
    [string]$Model = "",
    [switch]$VerifyOnly,
    [switch]$NoRestart
)

$ErrorActionPreference = "Stop"

function Write-Step {
    param([string]$Text)
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Text)
    Write-Host "    OK  $Text" -ForegroundColor Green
}

function Write-Warn {
    param([string]$Text)
    Write-Host "    !!  $Text" -ForegroundColor Yellow
}

function Get-EnvValue {
    param([string[]]$Lines, [string]$Key)
    $pattern = "^\s*" + [regex]::Escape($Key) + "\s*=\s*(.*)$"
    foreach ($line in $Lines) {
        $match = [regex]::Match($line, $pattern)
        if ($match.Success) {
            return $match.Groups[1].Value.Trim()
        }
    }
    return $null
}

function Set-EnvValue {
    param([string[]]$Lines, [string]$Key, [string]$Value)
    $pattern = "^\s*" + [regex]::Escape($Key) + "\s*="
    $updated = New-Object System.Collections.Generic.List[string]
    $found = $false
    foreach ($line in $Lines) {
        if ($line -match $pattern) {
            $updated.Add("$Key=$Value")
            $found = $true
        }
        else {
            $updated.Add($line)
        }
    }
    if (-not $found) {
        $updated.Add("$Key=$Value")
    }
    return $updated.ToArray()
}

# ---------------------------------------------------------------- locations

$RepoRoot = $PSScriptRoot
while ($RepoRoot -and -not (Test-Path (Join-Path $RepoRoot ".env"))) {
    $parent = Split-Path -Parent $RepoRoot
    if (-not $parent -or $parent -eq $RepoRoot) {
        $RepoRoot = ""
        break
    }
    $RepoRoot = $parent
}
if (-not $RepoRoot -or -not (Test-Path (Join-Path $RepoRoot ".env"))) {
    throw "Could not find .env above $PSScriptRoot. Run the script from inside the repository."
}

$EnvPath = Join-Path $RepoRoot ".env"
$originalLines = [System.IO.File]::ReadAllLines($EnvPath)
$utf8 = New-Object System.Text.UTF8Encoding($false)

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    throw "The 'ollama' command is not on PATH. Start the Ollama app first."
}

$configured = Get-EnvValue -Lines $originalLines -Key "OLLAMA_MODELS"
if (-not $Model) {
    if ($configured) {
        $Model = ($configured -split ",")[0].Trim()
    }
    else {
        $Model = "jarvis-4b"
    }
}

$baseName = ($Model -split ":")[0]
$fastName = "$baseName-fast"
if ($baseName -like "*-fast") {
    $fastName = $baseName
}

# ---------------------------------------------------------------- verify only

if ($VerifyOnly) {
    Write-Step "Current configuration"
    Write-Host "    repository : $RepoRoot"
    Write-Host "    model      : $Model"
    Write-Host "    fast model : $fastName"
    Write-Host "    ollama     : $((Get-Command ollama).Source)"
    Write-Step "ollama ps"
    ollama ps
    Write-Step "Model parameters"
    ollama show $Model --parameters
    return
}

# ---------------------------------------------------------------- build model

Write-Step "Rebuilding $Model with num_ctx $NumCtx"
$modelfile = Join-Path $env:TEMP "Modelfile.buddy-fast"
$content = "FROM $Model`nPARAMETER num_ctx $NumCtx`n"
[System.IO.File]::WriteAllText($modelfile, $content, $utf8)

& ollama create $fastName -f $modelfile
if ($LASTEXITCODE -ne 0) {
    throw "ollama create failed with exit code $LASTEXITCODE."
}
Write-Ok "created $fastName"

# ---------------------------------------------------------------- update .env

Write-Step "Updating .env"
$lines = $originalLines
$lines = Set-EnvValue -Lines $lines -Key "OLLAMA_MODELS" -Value $fastName
$lines = Set-EnvValue -Lines $lines -Key "LLM_CHAT_TIMEOUT" -Value "45"
$lines = Set-EnvValue -Lines $lines -Key "LLM_TOOL_TIMEOUT" -Value "120"
# Older checkouts also read these aliases; only rewrite the ones that point at
# the model we just rebuilt, so a deliberately larger model is left alone.
foreach ($alias in @("OLLAMA_FAST_MODEL", "OLLAMA_BIG_MODEL")) {
    if ((Get-EnvValue -Lines $lines -Key $alias) -eq $Model) {
        $lines = Set-EnvValue -Lines $lines -Key $alias -Value $fastName
        Write-Ok "$alias=$fastName"
    }
}
[System.IO.File]::WriteAllLines($EnvPath, $lines, $utf8)
Write-Ok "OLLAMA_MODELS=$fastName"
Write-Ok "LLM_CHAT_TIMEOUT=45, LLM_TOOL_TIMEOUT=120"

# ---------------------------------------------------------------- environment

Write-Step "Disabling the Vulkan backend for this user"
[Environment]::SetEnvironmentVariable("OLLAMA_VULKAN", "false", "User")
# Also set it for this process so the Ollama app we launch below inherits it.
$env:OLLAMA_VULKAN = "false"
Write-Ok "OLLAMA_VULKAN=false (takes effect on the next Ollama start)"

# ---------------------------------------------------------------- restart

if (-not $NoRestart) {
    Write-Step "Restarting Ollama"
    Get-Process -Name "ollama*" -ErrorAction SilentlyContinue |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2

    $app = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama app.exe"
    if (Test-Path $app) {
        if (-not (Get-Process -Name "ollama app" -ErrorAction SilentlyContinue)) {
            Start-Process -FilePath $app | Out-Null
        }
    }
    else {
        Write-Warn "Ollama desktop app not found; start it from the Start menu."
    }

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        & ollama list *> $null
        if ($LASTEXITCODE -eq 0) {
            $ready = $true
            break
        }
    }
    if ($ready) {
        Write-Ok "Ollama API is responding"
    }
    else {
        Write-Warn "Ollama did not come back within 30 s; check the tray icon."
    }
}

# ---------------------------------------------------------------- warm up

Write-Step "Warming $fastName (first load can take ~30 s)"
try {
    $body = @{
        model    = $fastName
        messages = @(@{ role = "user"; content = "hi" })
        stream   = $false
        think    = $false
        options  = @{ num_predict = 8 }
    } | ConvertTo-Json -Depth 6
    Invoke-RestMethod -Uri "http://localhost:11434/api/chat" `
        -Method Post -Body $body -ContentType "application/json" -TimeoutSec 180 | Out-Null
    Write-Ok "model loaded"
}
catch {
    Write-Warn "Warm-up skipped: $($_.Exception.Message)"
}

# ---------------------------------------------------------------- verify

Write-Step "ollama ps"
ollama ps

Write-Host ""
Write-Host "Done. Expected: CONTEXT 4096 and a higher GPU share." -ForegroundColor Green
Write-Host "Then restart Buddy so it picks up the new .env values." -ForegroundColor Green
