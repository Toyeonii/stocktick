@echo off
cd /d "%~dp0"
rem Demo mode: no connection to KIS, all prices are fake (for UI work where KIS is blocked)
rem Window style: web = normal browser window (address bar, tabs), app = app window (no address bar)
set WINDOW=web
set PY=C:\Users\yeonj\AppData\Local\Programs\Python\Python312\python.exe
if not exist "%PY%" set PY=python

set STOCKTICK_MOCK=1
set STOCKTICK_WINDOW=%WINDOW%
"%PY%" app.py
pause
