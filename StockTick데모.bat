@echo off
cd /d "%~dp0"
rem Demo mode: no connection to KIS, all prices are fake (for UI work where KIS is blocked)
rem The app window (same as the real app) opens by itself, and the server exits a few minutes after the window is closed.
set STOCKTICK_MOCK=1
python app.py
pause
