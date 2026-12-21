# Start a release. GitHub tests it, builds the phone app and the Python package, and publishes them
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

function Set-Version($file, $pattern, $replacement) {
    $path = (Resolve-Path $file).Path
    $text = [IO.File]::ReadAllText($path)
    $new = [regex]::Replace($text, $pattern, $replacement)
    if ($new -ne $text) { [IO.File]::WriteAllText($path, $new, $utf8) }
}

$gradle = [IO.File]::ReadAllText((Resolve-Path android\app\build.gradle.kts).Path)
$code = [int]([regex]::Match($gradle, 'versionCode = (\d+)').Groups[1].Value)
$oldName = [regex]::Match($gradle, 'versionName = "([^"]+)"').Groups[1].Value
if ($oldName -ne $Version) {
    Set-Version android\app\build.gradle.kts 'versionCode = \d+' "versionCode = $($code + 1)"
    Set-Version android\app\build.gradle.kts 'versionName = "[^"]+"' "versionName = `"$Version`""
}
Set-Version pyproject.toml '(?m)^version = "[^"]+"' "version = `"$Version`""
Set-Version reelsift\__init__.py '__version__ = "[^"]+"' "__version__ = `"$Version`""

git add -A
git commit -m "Release $tag" 2>&1 | Out-Null
git tag -a $tag -m "Reelsift $tag"
git push origin HEAD
git push origin $tag
Write-Host "Pushed $tag. GitHub is building it now: see the Actions tab, then Releases."
