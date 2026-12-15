@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set "CHECK_ONLY=0"
if /i "%~1"=="--check" set "CHECK_ONLY=1"
set "PYEXE="
set "IMPORT_TEST=import tkinter, watchdog, langgraph, langchain, langchain_openai, pydantic_settings, py7zr, rarfile, pyzipper, requests, fastapi, uvicorn, aira.gui.app, aira.web"
set "CONFIG_TEST=from aira.config import Settings; Settings()"

for /f "usebackq delims=" %%I in (`py -3 -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%I"
if not defined PYEXE for /f "usebackq delims=" %%I in (`python -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%I"
if not defined PYEXE goto :no_python

"%PYEXE%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if errorlevel 1 goto :old_python

for %%I in ("%PYEXE%") do set "PYWEXE=%%~dpIpythonw.exe"
if not exist "%PYWEXE%" set "PYWEXE=%PYEXE%"

if not exist ".env" if exist ".env.example" copy /y ".env.example" ".env" >nul

"%PYEXE%" -c "%IMPORT_TEST%" >nul 2>&1
if errorlevel 1 (
    echo [AIResourceAgent] 检测到依赖缺失，正在安装 requirements.txt ...
    "%PYEXE%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 goto :install_failed
    "%PYEXE%" -c "%IMPORT_TEST%" >nul 2>&1
    if errorlevel 1 goto :preflight_failed
)

"%PYEXE%" -c "%CONFIG_TEST%" >nul 2>&1
if errorlevel 1 goto :config_failed

if "%CHECK_ONLY%"=="1" (
    echo Python : %PYEXE%
    echo Pythonw: %PYWEXE%
    echo Preflight OK
    exit /b 0
)

"%PYEXE%" -c "from aira.web import ensure_running; ensure_running()"
if errorlevel 1 goto :web_launch_failed

start "" /d "%~dp0" "%PYWEXE%" "%~dp0main.py"
if errorlevel 1 goto :launch_failed
exit /b 0

:no_python
echo.
echo [AIResourceAgent] 未找到 Python。
echo 请安装 Python 3.10 或更高版本，安装时勾选 "Add python.exe to PATH"。
echo 下载地址: https://www.python.org/downloads/windows/
echo.
pause
exit /b 1

:old_python
echo.
echo [AIResourceAgent] Python 版本过低，需要 3.10 或更高版本。
"%PYEXE%" -c "import sys; print(sys.version)"
echo.
pause
exit /b 1

:install_failed
echo.
echo [AIResourceAgent] 依赖安装失败，请手动执行：
echo "%PYEXE%" -m pip install -r "%~dp0requirements.txt"
echo.
pause
exit /b 1

:preflight_failed
echo.
echo [AIResourceAgent] 依赖安装后仍无法加载程序，错误如下：
"%PYEXE%" -c "%IMPORT_TEST%"
echo.
pause
exit /b 1

:config_failed
echo.
echo [AIResourceAgent] .env 配置有误，请检查配置页或 .env 文件：
"%PYEXE%" -c "%CONFIG_TEST%"
echo.
pause
exit /b 1

:launch_failed
echo.
echo [AIResourceAgent] GUI 启动失败，请尝试在命令行运行：
echo python main.py
echo.
pause
exit /b 1

:web_launch_failed
echo.
echo [AIResourceAgent] Web 服务启动失败，请检查 workspace\logs\web-service.log。
echo.
pause
exit /b 1
