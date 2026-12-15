@echo off
setlocal
pushd "%~dp0"

where py >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0start_web_service.py"
    set "RESULT=%ERRORLEVEL%"
    goto :result
)

where python >nul 2>&1
if not errorlevel 1 (
    python "%~dp0start_web_service.py"
    set "RESULT=%ERRORLEVEL%"
    goto :result
)

echo Python 3.10 or later was not found. Install Python or add it to PATH.
set "RESULT=1"

:result
if not "%RESULT%"=="0" (
    echo.
    echo Web service startup failed. Check the error above and workspace\logs\web-service.log.
) else (
    echo.
    echo Web service runs in the background: http://127.0.0.1:8765
)

echo.
echo Press any key to close this window.
pause >nul
popd
endlocal & exit /b %RESULT%
