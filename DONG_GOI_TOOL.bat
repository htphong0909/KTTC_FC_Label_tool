@echo off
setlocal
cd /d "%~dp0"

title KTTC_FC - Dong Goi Tool Gan Nhan

echo =======================================================
echo    KTTC_FC - DONG GOI TOOL GAN NHAN (STANDALONE)
echo =======================================================
echo.

set "PYTHON_EXE=python"
if exist ".venv\Scripts\python.exe" set "PYTHON_EXE=.venv\Scripts\python.exe"

"%PYTHON_EXE%" build_tool.py %*

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [!] Qua trinh dong goi bi loi voi ma %ERRORLEVEL%.
) else (
    echo.
    echo [*] Ban co the tim thay thu muc "Tool_Gan_Nhan" va file "KTTC_FC_Labeler_Setup.exe" ben trong thu muc "dist".
)

echo.
pause
