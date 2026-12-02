@echo off
cd /d "%~dp0"
echo Avvio finestra Google Chrome per il login su Facebook...
".\venv\Scripts\python.exe" -u setup_fb_session.py
echo.
echo Procedura terminata! Torna nella chat di Antigravity e scrivi "fatto".
pause
