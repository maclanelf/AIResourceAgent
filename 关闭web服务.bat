@echo off
setlocal
pushd "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0close_web_service.ps1"
set "RESULT=%ERRORLEVEL%"
echo.
pause
popd
endlocal & exit /b %RESULT%
