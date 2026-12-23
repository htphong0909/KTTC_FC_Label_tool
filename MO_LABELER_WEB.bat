@echo off
setlocal
chcp 65001 >nul
title KTTC_FC Video Labeler (Web - ftchcm3)

if not defined LABELER_URL set "LABELER_URL=http://100.78.225.30:5055"

echo =======================================================
echo   KTTC_FC VIDEO LABELER - WEB SERVER (ftchcm3)
echo   Dia chi: %LABELER_URL%
echo =======================================================
echo.

set "BROWSER="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "BROWSER=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%LocalAppData%\Google\Chrome\Application\chrome.exe" set "BROWSER=%LocalAppData%\Google\Chrome\Application\chrome.exe"
if not defined BROWSER if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if not defined BROWSER if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "BROWSER=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"

if defined BROWSER (
    echo [*] Dang mo ung dung bang cua so gon...
    start "" "%BROWSER%" --app=%LABELER_URL% --window-size=1600,950
) else (
    echo [*] Dang mo ung dung tren trinh duyet mac dinh...
    start "" "%LABELER_URL%"
)

exit /b 0
