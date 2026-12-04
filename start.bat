@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ============================================
echo   Okom - local development
echo ============================================
echo.

REM ---- preflight -------------------------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo [X] No virtualenv found at .venv
  echo     Run: python -m venv .venv ^&^& .venv\Scripts\python -m pip install -e ".[agents,dev]"
  goto :fail
)

if not exist ".env" (
  echo [X] No .env file. Copy .env.example to .env and fill it in.
  goto :fail
)

if not exist "web\node_modules" (
  echo [X] web\node_modules missing. Run: cd web ^&^& npm install
  goto :fail
)

REM ---- read .env -------------------------------------------------------
REM tokens=1,* keeps everything after the first '=' intact, so query strings
REM like ?sslmode=require survive. eol=# skips comment lines.
set "DB_POOLED="
set "DB_DIRECT="
for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
  if /i "%%A"=="DATABASE_URL"        set "DB_POOLED=%%B"
  if /i "%%A"=="WORKER_DATABASE_URL" set "DB_DIRECT=%%B"
)

if not defined DB_POOLED (
  echo [X] DATABASE_URL is not set in .env
  echo     Add the Neon POOLED connection string ^(host contains "-pooler"^).
  goto :fail
)

REM The worker holds longer transactions than the pooler's transaction mode
REM handles well, so it wants the direct endpoint. Fall back with a warning
REM rather than silently pointing it at the pooler.
if not defined DB_DIRECT (
  echo [!] WORKER_DATABASE_URL not set - worker will use the pooled endpoint.
  echo     Expect intermittent failures. Add the direct endpoint ^(no "-pooler"^).
  set "DB_DIRECT=!DB_POOLED!"
)

REM ---- launch ----------------------------------------------------------
REM Each in its own window so logs stay readable and Ctrl-C kills one service.
REM The API reads .env by itself; only the worker needs an override.

echo Starting API      -^> http://localhost:8000
start "Okom API" cmd /k .venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000

echo Starting worker   -^> direct endpoint
start "Okom Worker" cmd /k "set "DATABASE_URL=!DB_DIRECT!"& .venv\Scripts\python.exe -m worker"

echo Starting web      -^> http://localhost:5173
start "Okom Web" cmd /k cd web ^&^& npm run dev

echo.
echo All three launched in separate windows.
echo.
echo   App    http://localhost:5173
echo   API    http://localhost:8000/docs
echo   Health http://localhost:8000/health
echo.
echo Close a window to stop that service.
goto :eof

:fail
echo.
pause
exit /b 1
