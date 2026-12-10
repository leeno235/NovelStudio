@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Missing project Python environment: .venv
  pause
  exit /b 1
)
if not defined NOVELSTUDIO_OLLAMA_MODEL set "NOVELSTUDIO_OLLAMA_MODEL=qwen2.5:3b"
pushd apps\web
call npm.cmd run build
if errorlevel 1 (
  popd
  pause
  exit /b 1
)
popd
echo Open http://127.0.0.1:8000 in your browser. Press Ctrl+C to stop.
".venv\Scripts\python.exe" -m uvicorn backend.app.mvp:app --host 127.0.0.1 --port 8000
if errorlevel 1 pause
