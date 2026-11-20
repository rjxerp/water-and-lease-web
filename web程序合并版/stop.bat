@echo off
rem ===== Merged System - Stop Script =====
rem Frees the ports of both subsystems (8088 water / 8000 lease).
rem Useful when a stale process holds a port and blocks the next start.
rem
rem 2026-11-20: the kill order was changed from "force-kill directly" to
rem   "terminate first, force-kill only as a fallback".
rem Reason: a forced kill (taskkill /F) leaves SQLite lock / WAL residue behind,
rem   which makes the next startup report "unable to open database file" and
rem   takes about 2-3 minutes to recover (it is not data corruption, but it
rem   looks like one to the user). A graceful terminate lets the service close
rem   its own database connections properly. /F is kept only as a fallback for
rem   processes that refuse to exit on their own.
rem ASCII-only, CRLF
setlocal
for %%P in (8088 8000) do call :killport %%P
pause
endlocal
exit /b 0

:killport
set "PORT=%1"
netstat -ano | findstr ":%PORT%" | findstr "LISTENING" >nul 2>nul
if errorlevel 1 (
  echo [OK] Port %PORT% free.
  goto :eof
)
echo [INFO] Process(es) listening on port %PORT%:
netstat -ano | findstr ":%PORT%" | findstr "LISTENING"
for /f "tokens=5" %%K in ('netstat -ano ^| findstr ":%PORT%" ^| findstr "LISTENING"') do (
  echo [INFO] Terminating PID %%K gracefully ...
  taskkill /PID %%K >nul 2>nul
)
rem Wait up to ~4s for a graceful exit, then force-kill whatever is left
ping -n 4 127.0.0.1 >nul
for /f "tokens=5" %%K in ('netstat -ano ^| findstr ":%PORT%" ^| findstr "LISTENING"') do (
  echo [WARN] PID %%K still alive - force killing as fallback ...
  taskkill /F /PID %%K >nul 2>nul
)
ping -n 2 127.0.0.1 >nul
netstat -ano | findstr ":%PORT%" | findstr "LISTENING" >nul 2>nul
if errorlevel 1 (
  echo [OK] Port %PORT% released.
) else (
  echo [WARN] Port %PORT% still busy - try running as Administrator.
)
goto :eof
