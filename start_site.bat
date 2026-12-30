@echo off
chcp 65001 >nul
cd /d "%~dp0"
if "%DOTA_HOST%"=="" set DOTA_HOST=192.168.1.45
if "%DOTA_PORT%"=="" set DOTA_PORT=8000
echo Starting Dota 2 site at http://%DOTA_HOST%:%DOTA_PORT%
echo Press Ctrl+C to stop the server.
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://%DOTA_HOST%:%DOTA_PORT%"
python -m backend.app
if errorlevel 1 (
    echo.
    echo Server stopped with an error.
)
echo.
pause
