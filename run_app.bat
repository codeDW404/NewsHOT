@echo off
cd /d "%~dp0"

set "PY="

for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do (
  if exist "%%~D\python.exe" (
    "%%~D\python.exe" -c "import uvicorn,fastapi" >nul 2>nul && set "PY=%%~D\python.exe"
  )
)

if not defined PY (
  python -c "import uvicorn,fastapi" >nul 2>nul && set "PY=python"
)

if not defined PY (
  py -3 -c "import uvicorn,fastapi" >nul 2>nul && set "PY=py -3"
)

if not defined PY (
  echo [NewsHOT] Python with uvicorn/fastapi not found.
  echo Install dependencies: pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)

echo [NewsHOT] Using Python: %PY%
%PY% run_app.py %*
if errorlevel 1 (
  echo.
  echo [NewsHOT] Failed to start. See error above.
  pause
)
