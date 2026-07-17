$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BuildDir = Join-Path $Root "build"
$ReleaseDir = Join-Path $Root "release"
$AppReleaseDir = Join-Path $ReleaseDir "VoiceGameTranslator"
$PyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path -LiteralPath $PyInstaller)) {
    throw "PyInstaller was not found in the project environment."
}

foreach ($Target in @($BuildDir, $AppReleaseDir)) {
    $ResolvedRoot = [System.IO.Path]::GetFullPath($Root)
    $ResolvedTarget = [System.IO.Path]::GetFullPath($Target)
    if (-not $ResolvedTarget.StartsWith($ResolvedRoot, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Unsafe build path: $ResolvedTarget"
    }
    if (Test-Path -LiteralPath $ResolvedTarget) {
        Remove-Item -LiteralPath $ResolvedTarget -Recurse -Force
    }
}

New-Item -ItemType Directory -Path $ReleaseDir -Force | Out-Null

& $PyInstaller `
    --noconfirm `
    --clean `
    --distpath $ReleaseDir `
    --workpath $BuildDir `
    (Join-Path $Root "VoiceGameTranslator.spec")

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE."
}

$Executable = Join-Path $AppReleaseDir "VoiceGameTranslator.exe"
if (-not (Test-Path -LiteralPath $Executable)) {
    throw "The release executable was not created."
}

foreach ($Document in @("README.md", "PRIVACY.md", "THIRD_PARTY_NOTICES.md")) {
    Copy-Item -LiteralPath (Join-Path $Root $Document) -Destination $AppReleaseDir -Force
}

$PreviousQtPlatform = $env:QT_QPA_PLATFORM
try {
    $env:QT_QPA_PLATFORM = "offscreen"
    & $Executable --smoke-test
    if ($LASTEXITCODE -ne 0) {
        throw "The packaged application smoke test failed with exit code $LASTEXITCODE."
    }
} finally {
    $env:QT_QPA_PLATFORM = $PreviousQtPlatform
}

$IsccCandidates = @(@(
    (Get-Command ISCC.exe -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
) | Where-Object { $_ -and (Test-Path -LiteralPath $_) })

if ($IsccCandidates.Count -gt 0) {
    & $IsccCandidates[0] (Join-Path $Root "installer.iss")
    if ($LASTEXITCODE -ne 0) {
        throw "Installer build failed with exit code $LASTEXITCODE."
    }
} else {
    Write-Warning "Inno Setup was not found. The portable release was built successfully."
}

$HashLines = @()
foreach ($Artifact in @(
    $Executable,
    (Join-Path $ReleaseDir "VoiceGameTranslator-Setup-1.0.0.exe")
)) {
    if (Test-Path -LiteralPath $Artifact) {
        $Hash = Get-FileHash -LiteralPath $Artifact -Algorithm SHA256
        $HashLines += "$($Hash.Hash)  $([System.IO.Path]::GetFileName($Artifact))"
    }
}
$HashLines | Set-Content -LiteralPath (Join-Path $ReleaseDir "SHA256SUMS.txt") -Encoding ASCII

Write-Host "Release ready: $Executable"
