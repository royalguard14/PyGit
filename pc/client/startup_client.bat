@echo off
setlocal
set "APP=C:\sufyan\SufyanPisoNetTimer.exe"
if not exist "%APP%" (
  echo SufyanPisoNetTimer.exe was not found at C:\sufyan.
  exit /b 1
)
start "" "%APP%"
exit /b 0
