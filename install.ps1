# Reelsift installer for Windows.
#   irm https://raw.githubusercontent.com/Virus7976/Reelsift/main/install.ps1 | iex
# Options (download the script first to pass them):  -NoAI      (smallest install: sorting by name, size and copies only)
#                                                     -Cpu       (AI without the graphics card)
#                                                     -Describe  (speech to text, Ollama and its vision model, for
#                                                                 names and descriptions; a few GB)
# Installs into its own folder (%LOCALAPPDATA%\Programs\Reelsift), adds `reelsift` to your PATH, and touches nothing else.
# Run it again any time to update. Remove: delete that folder.
param([switch]$NoAI, [switch]$Cpu, [switch]$Describe, [string]$Ref = '')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$repo = 'Virus7976/Reelsift'
$home_ = "$env:LOCALAPPDATA\Programs\Reelsift"

function Say($t) { Write-Host "  $t" -ForegroundColor DarkGray }
function Step($t) { Write-Host "> $t" -ForegroundColor Magenta }

Write-Host ""
Write-Host "  Reelsift" -ForegroundColor White
Write-Host "  Keep the moments. Lose the rest." -ForegroundColor DarkGray
Write-Host ""

# 1. Python 3.10+
Step "Python"
$py = $null
foreach ($c in @('py -3', 'python', 'python3')) {
    try {
        $exe = & ([scriptblock]::Create("$c -c `"import sys; print(sys.executable if sys.version_info >= (3, 10) else '')`"")) 2>$null
        if ($exe -and (Test-Path $exe)) { $py = $exe; break }
    } catch {}
}
if (-not $py) {
    Say "Installing Python 3.12 with winget ..."
    winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements | Out-Null
    $py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
    if (-not (Test-Path $py)) { throw "Python could not be installed. Install Python 3.10 or newer from python.org and run this again." }
}
Say $py

# 2. ffmpeg (for previews and compression)
Step "ffmpeg"
$ff = Get-Command ffmpeg -ErrorAction SilentlyContinue
if (-not $ff) { $ff = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\*FFmpeg*\*\bin\ffmpeg.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (-not $ff) {
    Say "Installing ffmpeg with winget ..."
    winget install -e --id Gyan.FFmpeg --silent --accept-package-agreements --accept-source-agreements | Out-Null
} else { Say "found" }

# 2b. ExifTool (titles, descriptions and people written into each file)
Step "ExifTool"
$et = Get-Command exiftool -ErrorAction SilentlyContinue
if (-not $et) { $et = Get-ChildItem "$env:LOCALAPPDATA\Programs\ExifTool\exiftool.exe", "$env:ProgramFiles\ExifTool\exiftool.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 }
if (-not $et) {
    Say "Installing ExifTool with winget ..."
    winget install -e --id OliverBetz.ExifTool --silent --accept-package-agreements --accept-source-agreements | Out-Null
} else { Say "found" }

# 3. Reelsift in its own environment
Step "Reelsift"
if (-not (Test-Path "$home_\Scripts\python.exe")) { & $py -m venv $home_ }
$vpy = "$home_\Scripts\python.exe"
& $vpy -m pip install -q --upgrade pip 2>$null | Out-Null
if (-not $Ref) {
    try { $Ref = (Invoke-RestMethod "https://api.github.com/repos/$repo/releases/latest").tag_name } catch { $Ref = 'main' }
}
$src = if ($Ref -eq 'main') { "https://github.com/$repo/archive/refs/heads/main.zip" } else { "https://github.com/$repo/archive/refs/tags/$Ref.zip" }
$parts = @()
if (-not $NoAI) { $parts += $(if ($Cpu) { 'ai' } else { 'ai-directml' }) }
if ($Describe) { $parts += 'describe' }
$extra = if ($parts) { '[' + ($parts -join ',') + ']' } else { '' }
Say "reelsift$extra from $Ref"
& $vpy -m pip install -q --upgrade "reelsift$extra @ $src"
if ($LASTEXITCODE) { throw "pip could not install Reelsift." }
# Speech to text pulls in the plain (CPU) onnxruntime, which replaces the graphics-card one: put DirectML back.
if ($Describe -and -not $NoAI -and -not $Cpu) {
    & $vpy -m pip uninstall -y -q onnxruntime 2>$null | Out-Null
    & $vpy -m pip install -q --force-reinstall --no-deps onnxruntime-directml
}

# 3b. Ollama and a vision model, for `reelsift describe`
if ($Describe) {
    Step "Ollama"
    $ol = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $ol) { $ol = Get-ChildItem "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" -ErrorAction SilentlyContinue | Select-Object -First 1 }
    if (-not $ol) {
        Say "Installing Ollama with winget ..."
        winget install -e --id Ollama.Ollama --silent --accept-package-agreements --accept-source-agreements | Out-Null
        $ol = Get-ChildItem "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    }
    if ($ol) {
        Say "downloading the vision model (qwen3.5:4b, about 3 GB) ..."
        & $(if ($ol.Source) { $ol.Source } else { $ol.FullName }) pull qwen3.5:4b
    } else { Say "Ollama could not be installed: get it from https://ollama.com, then run: ollama pull qwen3.5:4b" }
}

# 4. On PATH
$bin = "$home_\Scripts"
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if (($userPath -split ';') -notcontains $bin) {
    [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ";$bin"), 'User')
    Say "added to your PATH (open a new terminal)"
}
$env:Path = "$env:Path;$bin"

Write-Host ""
& "$bin\reelsift.exe" doctor
Write-Host ""
# Other computers on the home network: the page from a phone or another PC, and workers helping each other.
# Windows blocks them until a rule lets them in; this asks once (one admin prompt) and never again.
Step "Home network"
& "$bin\reelsift.exe" lan allow
Write-Host ""
# 5. Reelsift's page: a Start-menu shortcut, started at sign-in, and opened now. Folders and the scan are picked there.
Step "Reelsift's page"
& "$bin\reelsift.exe" web install
& "$bin\reelsift.exe" web
Write-Host ""
Write-Host "  Reelsift is open in your browser: pick your folders there and press Scan." -ForegroundColor White
Write-Host "  Later, open it from the Start menu: Reelsift."
Write-Host ""
