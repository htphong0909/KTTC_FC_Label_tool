@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

title KTTC_FC - Video Labeler and Slicer

echo =======================================================
echo    KTTC_FC - Video Labeler and Slicer Tool
echo =======================================================
echo.

set "PYTHON_EXE="
if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else (
    echo [!] Chua thay moi truong ao .venv.
    if exist "CAI_DAT_LABELER.bat" (
        echo [!] Vui long chay CAI_DAT_LABELER.bat truoc de cai dat tu dong.
        echo.
    )
    py -3.12 --version >nul 2>nul
    if %ERRORLEVEL% EQU 0 (
        set "PYTHON_EXE=py -3.12"
    ) else (
        set "PYTHON_EXE=python"
    )
)

echo [*] Dang khoi dong ung dung...
%PYTHON_EXE% -m tools.video_labeler.launcher

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [!] Ung dung thoat voi ma loi %ERRORLEVEL%.
    pause
)
