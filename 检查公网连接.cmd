@echo off
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp003_启动脚本\启动与检查.ps1" -Verify -Public
echo.
pause
