@echo off
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0启动与检查.ps1" -Verify -Public
set "exitCode=%errorlevel%"
echo.
pause

exit /b %exitCode%
