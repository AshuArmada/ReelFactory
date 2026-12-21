<#
.SYNOPSIS
Package Reel Factory into a standalone Windows desktop folder via PyInstaller.
Bundles static/templates assets and copies ffmpeg/ffprobe if available on PATH.
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

& $Python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller into environment..."
    & $Python -m pip install pyinstaller
}

Push-Location $Root
try {
    $AddData = @(
        "reelfactory\web\templates;reelfactory\web\templates",
        "reelfactory\web\static;reelfactory\web\static",
        "templates;templates",
        "brand.example.yaml;."
    )
    $Args = @(
        "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--specpath", "build",
        "--name", "ReelFactory",
        "--hidden-import", "webview.platforms.edgechromium",
        "--collect-submodules", "reelfactory"
    )
    foreach ($entry in $AddData) {
        $Args += @("--add-data", $entry)
    }
    $Args += "reelfactory\__main__.py"

    & $Python @Args
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    $DistBin = Join-Path $Root "dist\ReelFactory\bin"
    New-Item -ItemType Directory -Force -Path $DistBin | Out-Null
    foreach ($exe in @("ffmpeg.exe", "ffprobe.exe")) {
        $cmd = Get-Command $exe -ErrorAction SilentlyContinue
        if ($cmd) {
            Copy-Item $cmd.Source -Destination (Join-Path $DistBin $exe) -Force
            Write-Host "Bundled $($cmd.Source) -> $DistBin\$exe"
        }
    }
    Write-Host "Desktop build ready at: $(Join-Path $Root 'dist\ReelFactory\ReelFactory.exe')"
}
finally {
    Pop-Location
}
