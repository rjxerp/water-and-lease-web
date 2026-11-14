@echo off
rem ===== Merged System - Stop Script =====
rem Frees the ports of both subsystems (8088 water / 8000 lease).
rem Useful when a stale process holds a port and blocks the next start.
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
  echo [INFO] Killing PID %%K ...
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
