@echo off
cd /d "C:\Users\THINKBOOK\Videos\Discord2Discord"

REM Start a new minimized cmd window, activate venv and run the bot in that window
start "Discord2Discord" /min cmd /c "call venv\Scripts\activate.bat && python d2d.py >> d2d.log 2>&1"

REM Exit this starter window immediately
exit