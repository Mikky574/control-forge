@echo off
setlocal
chcp 65001 >nul
set "EXE_NAME=ControlForge-v1.1.1.exe"
set "EXE_URL=https://github.com/Mikky574/control-forge/releases/download/v1.1.1/ControlForge-v1.1.1.exe"
set "TARGET=%~dp0%EXE_NAME%"

if exist "%TARGET%" (
  echo [OK] %EXE_NAME% already exists at: "%TARGET%"
  pause
  exit /b 0
)

echo Downloading %EXE_NAME% ...
echo Source: %EXE_URL%
where curl.exe >nul 2>nul
if %errorlevel%==0 (
  curl.exe -fL --progress-bar -o "%TARGET%.part" "%EXE_URL%"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%EXE_URL%' -OutFile '%TARGET%.part'"
)
if errorlevel 1 (
  if exist "%TARGET%.part" del /f /q "%TARGET%.part"
  echo [ERROR] Download failed. Check network/proxy and retry.
  pause
  exit /b 1
)
move /y "%TARGET%.part" "%TARGET%" >nul
echo [OK] Downloaded successfully: "%TARGET%"
echo You can now double-click %EXE_NAME% to launch ControlForge.
pause
exit /b 0
