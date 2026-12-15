@echo off
cd /d "%~dp0"
rem Window style: web = start the server only (open it yourself via a shortcut/bookmark), app = start the server and open an app window (no address bar)
set WINDOW=web
set PY=C:\Users\yeonj\AppData\Local\Programs\Python\Python312\python.exe
if not exist "%PY%" set PY=python
set WHALE=C:\Program Files\Naver\Naver Whale\Application\whale.exe

start "StockTick server" "%PY%" app.py
timeout /t 3 >nul
if /i "%WINDOW%"=="app" if exist "%WHALE%" (
    start "" "%WHALE%" --app=http://localhost:5000 --start-maximized --user-data-dir="%~dp0whale-profile"
)
