@echo off
rem ================================================================
rem  Merged System - Chinese Menu Launcher (water 8088 + lease 8000)
rem  Double click shows a menu; pick 1/2/3 to start, 0 to quit.
rem  Empty or invalid input is rejected and the menu re-prompts.
rem
rem  ENCODING WARNING: this file MUST be saved as ANSI (GBK) with
rem  CRLF line endings. Do NOT resave as UTF-8 or with LF only,
rem  or the Chinese menu turns into mojibake / goto labels break.
rem
rem  EDIT START COMMANDS in the [CONFIG] block below (3 lines).
rem  Interpreter pick uses the full-dependency rule (:try probe),
rem  remembered in .python_exe.txt; isolated envs are skipped.
rem ================================================================
setlocal EnableDelayedExpansion
chcp 936 >nul
cd /d "%~dp0"
title 合并版系统启动菜单

set "DEPPROBE=import flask,fastapi,bcrypt,openpyxl,reportlab,xlrd,uvicorn,jwt,multipart"
set "PY="

rem #################### [ 启动命令配置区 ] ####################
rem  想修改某个系统的启动方式, 只改下面三行等号右侧即可。
rem  --open : 启动完成后自动打开浏览器, 不需要可删掉。
rem  也可以换成其他命令, 例如: set "CMD_WATER=其他启动脚本.bat"
rem ############################################################
set "CMD_WATER=run.py --only water --open"
set "CMD_LEASE=run.py --only lease --open"
set "CMD_BOTH=run.py --open"
rem  [4] 生产模式: waitress 多线程 WSGI, 适合多人同时使用; 需要 pip install waitress
set "CMD_PROD=run.py --open --prod"
rem ############################################################

rem ---- 1) remembered interpreter (root\.python_exe.txt) ----
if exist "%~dp0.python_exe.txt" (
  set /p PYLAST=<"%~dp0.python_exe.txt"
  if defined PYLAST if exist "!PYLAST!" call :try "!PYLAST!"
)

rem ---- 2) project virtualenv ----
if not defined PY if exist "%~dp0.venv\Scripts\python.exe" call :try "%~dp0.venv\Scripts\python.exe"

rem ---- 3) common install dirs ----
if not defined PY for /d %%D in ("D:\Python3*" "C:\Python3*" "%LOCALAPPDATA%\Programs\Python\Python3*") do (
  if exist "%%~D\python.exe" if not defined PY call :try "%%~D\python.exe"
)

rem ---- 4) PATH python/python3, skipping isolated environments ----
if not defined PY for %%N in (python python3) do (
  if not defined PY for /f "delims=" %%P in ('where %%N 2^>nul') do (
    echo %%P| findstr /i /c:".workbuddy" /c:"hermes" /c:"WindowsApps" /c:".local\bin" /c:"uv\python" >nul 2>nul
    if errorlevel 1 if not defined PY call :try "%%P"
  )
)

rem ---- 5) py launcher (3.13 .. 3.10) ----
if not defined PY for /f "delims=" %%P in ('where py 2^>nul') do (
  if not defined PY for %%V in (3.13 3.12 3.11 3.10) do (
    for /f "delims=" %%E in ('%%P -%%V -c "import sys;print(sys.executable)" 2^>nul') do (
      if not defined PY call :try "%%E"
    )
  )
)

if not defined PY (
  echo.
  echo [错误] 未找到依赖齐全的 Python 解释器。
  echo        已探测: .python_exe.txt / .venv / D:\Python3* / C:\Python3* / PATH / py
  echo        解决办法: 安装 Python 3.10+ 并执行  pip install -r requirements.txt
  echo        然后重新双击 start.bat。
  echo.
  pause
  exit /b 1
)

rem ---- remember the pick ----
> "%~dp0.python_exe.txt" echo !PY!

:menu
chcp 936 >nul 2>nul
cls
echo.
echo  ==================================================
echo               合并版系统启动菜单
echo  ==================================================
echo.
echo     [1] 水电费管理系统       (端口 8088)
echo     [2] 租赁合同管理系统     (端口 8000)
echo     [3] 全部启动             (两个系统一起运行)
echo     [4] 生产模式启动         (两系统, waitress 多线程)
echo     [0] 退出
echo.
set "choice="
set /p "choice=  请输入数字后回车: "
if defined choice set "choice=!choice: =!"
if not defined choice (
  echo.
  echo  [提示] 输入为空, 请输入 0-4 之间的数字...
  ping -n 3 127.0.0.1 >nul
  goto :menu
)
if "!choice!"=="1" goto :do_water
if "!choice!"=="2" goto :do_lease
if "!choice!"=="3" goto :do_both
if "!choice!"=="4" goto :do_prod
if "!choice!"=="0" goto :bye
echo.
echo  [提示] 无效输入 "!choice!", 请输入 0-4 之间的数字...
ping -n 3 127.0.0.1 >nul
goto :menu

:do_water
echo.
echo  [启动] Python: !PY!
echo  [启动] 命令  : !CMD_WATER! %*
echo  [启动] 水电费管理系统 (端口 8088) ... 运行中按 Ctrl+C 停止
echo  --------------------------------------------------
"!PY!" !CMD_WATER! %*
echo  --------------------------------------------------
echo  [提示] 系统已停止, 按任意键返回菜单...
pause >nul
goto :menu

:do_lease
echo.
echo  [启动] Python: !PY!
echo  [启动] 命令  : !CMD_LEASE! %*
echo  [启动] 租赁合同管理系统 (端口 8000) ... 运行中按 Ctrl+C 停止
echo  --------------------------------------------------
"!PY!" !CMD_LEASE! %*
echo  --------------------------------------------------
echo  [提示] 系统已停止, 按任意键返回菜单...
pause >nul
goto :menu

:do_both
echo.
echo  [启动] Python: !PY!
echo  [启动] 命令  : !CMD_BOTH! %*
echo  [启动] 水电费(8088) + 租赁合同(8000) ... 运行中按 Ctrl+C 停止
echo  --------------------------------------------------
"!PY!" !CMD_BOTH! %*
echo  --------------------------------------------------
echo  [提示] 系统已停止, 按任意键返回菜单...
pause >nul
goto :menu

:do_prod
echo.
echo  [启动] Python: !PY!
echo  [启动] 命令  : !CMD_PROD! %*
echo  [启动] 生产模式 (waitress 多线程), 两系统一起运行 ... 运行中按 Ctrl+C 停止
echo  --------------------------------------------------
"!PY!" !CMD_PROD! %*
echo  --------------------------------------------------
echo  [提示] 系统已停止, 按任意键返回菜单...
pause >nul
goto :menu

:bye
echo.
echo  已退出, 再见。
endlocal
exit /b 0

:try
"%~1" -c "%DEPPROBE%" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0
