@echo off
setlocal
title WeChat Style Reply Assistant
cd /d "%~dp0"

set "PY=C:\Users\PF\.workbuddy\binaries\python\versions\3.13.12\pythonw.exe"
set "PYC=C:\Users\PF\.workbuddy\binaries\python\versions\3.13.12\python.exe"

if not exist "%PY%" (
  where pythonw >nul 2>nul
  if %errorlevel%==0 (
    set "PY=pythonw"
    set "PYC=python"
  ) else (
    set "PY=python"
    set "PYC=python"
  )
)

"%PYC%" -c "import rapidocr_onnxruntime" >nul 2>nul
if errorlevel 1 (
  echo Installing OCR dependency, please wait...
  "%PYC%" -m pip install onnxruntime rapidocr-onnxruntime --no-deps
)

start "" "%PY%" "%~dp0main.py"

