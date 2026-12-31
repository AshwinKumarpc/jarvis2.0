@echo off
cd /d "%~dp0"
python jarvis_desktop.py %*
if errorlevel 1 pause
