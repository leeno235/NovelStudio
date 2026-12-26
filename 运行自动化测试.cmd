@echo off
setlocal
if not defined CODEX_HOME set "CODEX_HOME=%USERPROFILE%\.codex"
set "TOOL=%CODEX_HOME%\skills\dev-workflow\scripts\test-journal.mjs"
if not exist "%TOOL%" (
  echo Please install the dev-workflow skill on this computer first.
  pause
  exit /b 2
)
set "PROJECT=%~dp0."
node "%TOOL%" "%PROJECT%" run
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="2" (
  pause
  exit /b 2
)
node "%TOOL%" "%PROJECT%" serve --open
if errorlevel 1 (
  pause
  exit /b 2
)
exit /b %RESULT%
