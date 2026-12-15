@echo off
setlocal
set "ROOT=%~dp0"
if exist "%ROOT%.venv\Scripts\python.exe" (
  set "PY=%ROOT%.venv\Scripts\python.exe"
) else if exist "%ROOT%venv\Scripts\python.exe" (
  set "PY=%ROOT%venv\Scripts\python.exe"
) else (
  where py >nul 2>&1
  if not errorlevel 1 (
    set "PY=py -3"
  ) else (
    set "PY=python"
  )
)
%PY% -m card_mod_manager %*
if errorlevel 1 (
  echo.
  echo CardModManager exited with an error.
  echo Make sure dependencies are installed: pip install -r requirements.txt
  pause
)
endlocal