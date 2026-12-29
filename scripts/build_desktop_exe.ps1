<#
.SYNOPSIS
Package Reel Factory into a standalone Windows desktop folder via PyInstaller.
Bundles static/templates assets and copies ffmpeg/ffprobe if available on PATH.
#>
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

& $Python -c "import importlib.util; raise SystemExit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller into environment..."
    & $Python -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Push-Location $Root
try {
    $AddData = @(
        "$Root\reelfactory\web\templates;reelfactory\web\templates",
        "$Root\reelfactory\web\static;reelfactory\web\static",
        "$Root\templates;templates",
        "$Root\brand.example.yaml;."
    )
    $BuildArgs = @(
        "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--specpath", "build",
        "--name", "ReelFactory",
        "--hidden-import", "webview.platforms.edgechromium",
        "--collect-submodules", "reelfactory",
        "--exclude-module", "langchain",
        "--exclude-module", "langchain_core",
        "--exclude-module", "langgraph",
        "--exclude-module", "langsmith",
        "--exclude-module", "langfuse",
        "--exclude-module", "opentelemetry"
    )
    foreach ($entry in $AddData) {
        $BuildArgs += @("--add-data", $entry)
    }
    $BuildArgs += "reelfactory\__main__.py"

    & $Python @BuildArgs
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
