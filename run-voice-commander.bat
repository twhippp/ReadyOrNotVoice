@echo off
cd /d "%~dp0"
python voice_commander.py %*
if errorlevel 1 pause
