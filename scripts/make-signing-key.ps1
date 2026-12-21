# One-time setup: make the phone app's release key (or reuse it) and copy it to the clipboard for GitHub secrets.
# The key and password stay in %USERPROFILE%\.reelsift-signing, outside the repo. Back that folder up:
# without it, a future APK cannot install over the app already on people's phones.
$ErrorActionPreference = 'Stop'
$dir = "$env:USERPROFILE\.reelsift-signing"
$jks = "$dir\release.jks"
$repo = 'Virus7976/video-photo-dedup-videos'

if (Test-Path $jks) {
    Write-Host "Using the key that is already at $jks."
    $pw = (Get-Content "$dir\password.txt" -Raw).Trim()
} else {
    $keytool = (Get-Command keytool -ErrorAction SilentlyContinue).Source
    if (-not $keytool -and $env:JAVA_HOME) { $keytool = "$env:JAVA_HOME\bin\keytool.exe" }
    if (-not $keytool -or -not (Test-Path $keytool)) { $keytool = "$env:USERPROFILE\.jdks\temurin-21\bin\keytool.exe" }
    if (-not (Test-Path $keytool)) { throw "keytool not found. Install a JDK (winget install EclipseAdoptium.Temurin.21.JDK) and run this again." }
    New-Item -ItemType Directory -Force $dir | Out-Null
    $pw = -join ((48..57 + 97..122) | Get-Random -Count 28 | ForEach-Object { [char]$_ })
    & $keytool -genkeypair -keystore $jks -alias reelsift -keyalg RSA -keysize 2048 -validity 10000 `
        -storepass $pw -keypass $pw -dname "CN=Reelsift, O=Personal" | Out-Null
    Set-Content "$dir\password.txt" $pw -Encoding ascii
}

Set-Clipboard ([Convert]::ToBase64String([IO.File]::ReadAllBytes($jks)))
Write-Host ""
Write-Host "STEP 1. The key is on your clipboard."
Write-Host "  https://github.com/$repo/settings/secrets/actions/new"
Write-Host "  Name:   ANDROID_KEYSTORE_B64"
Write-Host "  Secret: paste (Ctrl+V), then Add secret"
Read-Host "Press Enter when saved"

Set-Clipboard $pw
Write-Host ""
Write-Host "STEP 2. The password is on your clipboard."
Write-Host "  New repository secret again"
Write-Host "  Name:   ANDROID_KEYSTORE_PASSWORD"
Write-Host "  Secret: paste (Ctrl+V), then Add secret"
Read-Host "Press Enter when saved"

Set-Clipboard " "
Write-Host ""
Write-Host "Done. Clipboard cleared. Back up $dir (a copy on a USB stick is enough)."
