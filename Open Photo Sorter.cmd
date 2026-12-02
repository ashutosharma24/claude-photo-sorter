@echo off
rem Double-click this file in File Explorer to open the photo sorter (Windows).
rem Keep this window open while you use it; close it to stop the sorter.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 pause
