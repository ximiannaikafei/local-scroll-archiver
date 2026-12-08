@echo off
chcp 65001 >nul
cd /d "%~dp0" || exit /b 2
setlocal DisableDelayedExpansion
set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
set "PYTHON_ARGS="
if exist "%PYTHON_EXE%" goto menu

set "PYTHON_EXE=py"
set "PYTHON_ARGS=-3.12"
py -3.12 -c "pass" >nul 2>&1
if not errorlevel 1 goto menu
set "PYTHON_ARGS=-3.11"
py -3.11 -c "pass" >nul 2>&1
if not errorlevel 1 goto menu

set "PYTHON_EXE=python"
set "PYTHON_ARGS="
python -c "pass" >nul 2>&1
if not errorlevel 1 goto menu
echo 找不到可用的 Python，请先按 README 安装。
pause
exit /b 2

:menu
echo.
echo [1] 按目标名称自动定位并截屏
echo [2] 手动切窗纯截屏
echo [3] 框选/校准截屏区与输入禁区
echo [4] 演练模式（不操作键鼠）
echo [5] 打开归档根目录（默认 archives）
echo [0] 退出
choice /C 123450 /N /M "请选择："
if errorlevel 6 exit /b 0
if errorlevel 5 goto open_root
if errorlevel 4 goto dry_run
if errorlevel 3 goto calibrate
if errorlevel 2 goto manual
if errorlevel 1 goto auto
exit /b 0

:auto
set "ARCHIVE_MODE=--mode auto"
set "TARGET_PROMPT=输入目标名称："
goto prompt

:manual
set "ARCHIVE_MODE=--mode manual"
set "TARGET_PROMPT=输入归档名称："
goto prompt

:dry_run
set "ARCHIVE_MODE=--dry-run"
set "TARGET_PROMPT=输入演练目标名称："

:prompt
rem Keep user input out of cmd.exe command expansion.
set "LOCAL_SCROLL_ARCHIVER_TARGET="
set "LOCAL_SCROLL_ARCHIVER_MAX_PAGES="
set /p "LOCAL_SCROLL_ARCHIVER_TARGET=%TARGET_PROMPT%"
if not defined LOCAL_SCROLL_ARCHIVER_TARGET goto empty_target
set /p "LOCAL_SCROLL_ARCHIVER_MAX_PAGES=最大页数（回车使用默认值）："
"%PYTHON_EXE%" %PYTHON_ARGS% auto_archive.py %ARCHIVE_MODE% --launcher-input
set "LOCAL_SCROLL_ARCHIVER_TARGET="
set "LOCAL_SCROLL_ARCHIVER_MAX_PAGES="
goto after_run

:empty_target
echo 名称不能为空。
goto after_run

:calibrate
"%PYTHON_EXE%" %PYTHON_ARGS% auto_archive.py --calibrate
goto after_run

:open_root
"%PYTHON_EXE%" %PYTHON_ARGS% auto_archive.py --open-archive-root

:after_run
pause
goto menu
