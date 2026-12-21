# Reelsift installer for Windows.
#   irm https://raw.githubusercontent.com/Virus7976/video-photo-dedup-videos/main/install.ps1 | iex
# Options (download the script first to pass them):  -NoAI  (smallest install: sorting by name, size and copies only)
#                                                     -Cpu   (AI without the graphics card)
# Installs into its own folder (%LOCALAPPDATA%\Programs\Reelsift), adds `reelsift` to your PATH, and touches nothing else.
# Run it again any time to update. Remove: delete that folder.
param([switch]$NoAI, [switch]$Cpu, [string]$Ref = '')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$repo = 'Virus7976/video-photo-dedup-videos'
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

# 3. Reelsift in its own environment
Step "Reelsift"
if (-not (Test-Path "$home_\Scripts\python.exe")) { & $py -m venv $home_ }
$vpy = "$home_\Scripts\python.exe"
& $vpy -m pip install -q --upgrade pip 2>$null | Out-Null
if (-not $Ref) {
    try { $Ref = (Invoke-RestMethod "https://api.github.com/repos/$repo/releases/latest").tag_name } catch { $Ref = 'main' }
}
$src = if ($Ref -eq 'main') { "https://github.com/$repo/archive/refs/heads/main.zip" } else { "https://github.com/$repo/archive/refs/tags/$Ref.zip" }
$extra = if ($NoAI) { '' } elseif ($Cpu) { '[ai]' } else { '[ai-directml]' }
Say "reelsift$extra from $Ref"
& $vpy -m pip install -q --upgrade "reelsift$extra @ $src"
if ($LASTEXITCODE) { throw "pip could not install Reelsift." }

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
Write-Host "  Next, in a new terminal:" -ForegroundColor White
Write-Host "    reelsift init `"D:\Videos`" `"D:\Photos`"     (the folders to sort)"
Write-Host "    reelsift scan"
Write-Host "    reelsift review --phone"
Write-Host ""
