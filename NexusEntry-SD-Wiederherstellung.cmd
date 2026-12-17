@echo off
setlocal
title NexusEntry SD-Wiederherstellung

if not exist "%~dp0deploy\restore-sd.ps1" (
  echo FEHLER: deploy\restore-sd.ps1 wurde nicht gefunden.
  echo Die CMD-Datei muss im NexusEntry-Projektordner bleiben.
  pause
  exit /b 1
)

powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
  "Start-Process -FilePath 'powershell.exe' -Verb RunAs -Wait -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','""%~dp0deploy\restore-sd.ps1""')"

if errorlevel 1 (
  echo Die Wiederherstellung wurde nicht gestartet oder abgebrochen.
  pause
)
