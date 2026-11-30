@echo off
cd /d "%~dp0"
rem Demo mode: no connection to KIS, all prices are fake (for UI work where KIS is blocked)
set STOCKTICK_MOCK=1
start "" /b cmd /c "timeout /t 3 /nobreak >nul & start http://localhost:5000"
python app.py
pause
