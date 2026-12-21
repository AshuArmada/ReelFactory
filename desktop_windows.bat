@echo off
REM Launches Reel Factory as a standalone Windows desktop window with no console.
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\pythonw.exe" (
  if not exist ".venv\Scripts\python.exe" (
    echo [X] Virtual environment not found. Run setup_windows.bat first.
    pause
    exit /b 1
  )
)

where ollama >nul 2>nul
if errorlevel 1 (
  if exist "%LOCALAPPDATA%\Programs\Ollama\ollama.exe" (
    set "PATH=%LOCALAPPDATA%\Programs\Ollama;%PATH%"
  )
)

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" -m reelfactory desktop %*
) else (
  start "" ".venv\Scripts\python.exe" -m reelfactory desktop %*
)
