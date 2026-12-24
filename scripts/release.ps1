# Usually the version is already set in the pull request (python scripts/version.py bump X.Y.Z) and this only
# tags it. Start a release. GitHub tests it, builds the phone app and the Python package, and publishes them
# (see .github/workflows/release.yml).
#   1. Write the description in docs\releases\v<Version>.md
#   2. .\scripts\release.ps1 -Version 1.0.1
param([Parameter(Mandatory = $true)][string]$Version)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$tag = "v$Version"
$utf8 = New-Object System.Text.UTF8Encoding $false

$notesFile = "docs\releases\$tag.md"
if (-not (Test-Path $notesFile) -or -not (Get-Content $notesFile -Raw).Trim()) {
    throw "Write the release description first: $notesFile"
}

python scripts\version.py bump $Version
if ($LASTEXITCODE -ne 0) { throw "Couldn't set the version" }
python scripts\version.py check $tag
if ($LASTEXITCODE -ne 0) { throw "The versions don't match: see above" }

git add -A
git commit -m "Release $tag" 2>&1 | Out-Null
git tag -a $tag -m "Reelsift $tag"
git push origin HEAD
git push origin $tag
Write-Host "Pushed $tag. GitHub is building it now: see the Actions tab, then Releases."
