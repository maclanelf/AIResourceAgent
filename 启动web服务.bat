@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set "PYEXE="
set "IMPORT_TEST=import fastapi, uvicorn, aira.web"
set "CONFIG_TEST=from aira.config import Settings; Settings()"

for /f "usebackq delims=" %%I in (`py -3 -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%I"
if not defined PYEXE for /f "usebackq delims=" %%I in (`python -c "import sys;print(sys.executable)" 2^>nul`) do set "PYEXE=%%I"
if not defined PYEXE goto :no_python

"%PYEXE%" -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if errorlevel 1 goto :old_python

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

"%PYEXE%" -c "from aira.web import ensure_running; started=ensure_running(); print('Web 服务已启动' if started else 'Web 服务已在运行'); print('访问地址: http://127.0.0.1:8765')"
if errorlevel 1 goto :launch_failed
exit /b 0

:no_python
echo.
echo [AIResourceAgent] 未找到 Python，请安装 Python 3.10 或更高版本。
pause
exit /b 1

:old_python
echo.
echo [AIResourceAgent] Python 版本过低，需要 3.10 或更高版本。
"%PYEXE%" -c "import sys; print(sys.version)"
pause
exit /b 1

:install_failed
echo.
echo [AIResourceAgent] 依赖安装失败，请检查网络或手动安装 requirements.txt。
pause
exit /b 1

:preflight_failed
echo.
echo [AIResourceAgent] Web 服务依赖无法加载：
"%PYEXE%" -c "%IMPORT_TEST%"
pause
exit /b 1

:config_failed
echo.
echo [AIResourceAgent] .env 配置有误：
"%PYEXE%" -c "%CONFIG_TEST%"
pause
exit /b 1

:launch_failed
echo.
echo [AIResourceAgent] Web 服务启动失败。
echo 请检查 workspace\logs\web-service.log。
pause
exit /b 1
