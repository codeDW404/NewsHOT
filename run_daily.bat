@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY="

for /d %%D in ("%USERPROFILE%\.workbuddy\binaries\python\versions\*") do (
  if exist "%%~D\python.exe" (
    "%%~D\python.exe" -c "import feedparser,requests,yaml" >nul 2>nul && set "PY=%%~D\python.exe"
  )
)

if not defined PY (
  python -c "import feedparser,requests,yaml" >nul 2>nul && set "PY=python"
)

if not defined PY (
  py -3 -c "import feedparser,requests,yaml" >nul 2>nul && set "PY=py -3"
)

if not defined PY (
  echo [NewsHOT] Python with dependencies not found.
  echo Install dependencies: pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)

echo [NewsHOT] Using Python: %PY%
%PY% run_daily.py %*
echo.
echo [NewsHOT] Daily run finished, window kept open.
pause
