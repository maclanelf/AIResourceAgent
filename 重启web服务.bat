@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 (
    echo Could not open the project directory.
    pause
    exit /b 1
)

set "PYTHON_CMD=py -3"
where py >nul 2>&1
if not errorlevel 1 goto :stop

set "PYTHON_CMD=python"
where python >nul 2>&1
if not errorlevel 1 goto :stop

echo Python 3.10 or later was not found. Install Python or add it to PATH.
set "RESULT=1"
goto :finish

:stop
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\close_web_service.ps1"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
    echo Web service stop failed. Restart aborted.
    goto :finish
)

%PYTHON_CMD% ".\start_web_service.py"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
    echo Web service startup failed. Check the error above and workspace\logs\web-service.log.
)

:finish
echo.
pause
popd
endlocal & exit /b %RESULT%
