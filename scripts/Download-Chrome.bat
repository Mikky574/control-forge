@echo off
setlocal
chcp 65001 >nul
set "ZIP_NAME=chrome-win64-158.0.8127.107.zip"
set "ZIP_URL=https://github.com/Mikky574/cdp-control-picker/releases/download/v1.0.0/chrome-win64-158.0.8127.107.zip"
set "DEST_PARENT=%~dp0optional-dependencies"
set "DEST_DIR=%DEST_PARENT%\chrome-win64"
set "TMP_ZIP=%~dp0%ZIP_NAME%.part"

if exist "%DEST_DIR%\chrome.exe" (
  echo [OK] Portable Chrome is already ready at: "%DEST_DIR%\chrome.exe"
  pause
  exit /b 0
)

if not exist "%DEST_PARENT%" mkdir "%DEST_PARENT%"
echo Downloading %ZIP_NAME% (~206 MB) ...
echo Source: %ZIP_URL%
where curl.exe >nul 2>nul
if %errorlevel%==0 (
  curl.exe -fL --progress-bar -o "%TMP_ZIP%" "%ZIP_URL%"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri '%ZIP_URL%' -OutFile '%TMP_ZIP%'"
)
if errorlevel 1 (
  if exist "%TMP_ZIP%" del /f /q "%TMP_ZIP%"
  echo [ERROR] Download failed. Check network/proxy and retry.
  pause
  exit /b 1
)

echo Extracting to "%DEST_PARENT%" ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -Path '%TMP_ZIP%' -DestinationPath '%DEST_PARENT%' -Force"
if errorlevel 1 (
  echo [ERROR] Extraction failed.
  pause
  exit /b 1
)
del /f /q "%TMP_ZIP%"
if exist "%DEST_DIR%\chrome.exe" (
  echo [OK] Portable Chrome is ready: "%DEST_DIR%\chrome.exe"
  pause
  exit /b 0
)
echo [ERROR] chrome.exe not found after extraction. Please check "%DEST_PARENT%".
pause
exit /b 1
