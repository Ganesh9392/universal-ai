@echo off
rem One-command local start for Windows. Double-click or run: start.cmd
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
