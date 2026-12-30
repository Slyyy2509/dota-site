@echo off
chcp 65001 >nul
cd /d "%~dp0"
if "%DOTA_HOST%"=="" set DOTA_HOST=192.168.1.45
if "%DOTA_PORT%"=="" set DOTA_PORT=8000
if "%DOTA_RATING_PORT%"=="" set DOTA_RATING_PORT=8001
echo Starting Dota 2 site at http://%DOTA_HOST%:%DOTA_PORT%
start "dota-rating" /min /d "%~dp0dota-rating" cmd /c "python -m uvicorn app:app --host 127.0.0.1 --port %DOTA_RATING_PORT%"
echo Press Ctrl+C to stop the server.
start "" /b cmd /c "timeout /t 2 /nobreak >nul & start http://%DOTA_HOST%:%DOTA_PORT%"
python -m backend.app
if errorlevel 1 (
    echo.
    echo Server stopped with an error.
)
echo.
pause
