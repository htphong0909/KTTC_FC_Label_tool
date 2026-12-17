@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul

title KTTC_FC Labeler - Bo Cai Dat Tu Dong

set "SCRIPT_DIR=%~dp0"
if "%SCRIPT_DIR:~-1%"=="\" set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
set "REPO_URL=https://github.com/htphong0909/KTTC_FC_Label_tool.git"
set "ZIP_URL=https://github.com/htphong0909/KTTC_FC_Label_tool/archive/refs/heads/main.zip"

echo.
echo ===============================================================
echo   KTTC_FC LABELER - CAI DAT UNG DUNG GAN NHAN VIDEO
echo ===============================================================
echo.

:: 1. Detect In-place vs Standalone mode
if exist "%SCRIPT_DIR%\tools\video_labeler\launcher.py" if exist "%SCRIPT_DIR%\requirements.txt" (
    set "INSTALL_DIR=%SCRIPT_DIR%"
    echo [*] Phat hien ma nguon tai: "%INSTALL_DIR%"
    goto :check_python
)

echo [*] Khong thay ma nguon cung thu muc. Chuyen sang che do tai ve may...
set "DEFAULT_DIR=%USERPROFILE%\KTTC_FC_Labeler"
set "INSTALL_DIR="
set /p "INSTALL_DIR=Nhap thu muc cai dat (Enter de dung [%DEFAULT_DIR%]): "
if "%INSTALL_DIR%"=="" set "INSTALL_DIR=%DEFAULT_DIR%"
set "INSTALL_DIR=%INSTALL_DIR:"=%"

if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%" 2>nul
if not exist "%INSTALL_DIR%" (
    echo [LOI] Khong the tao thu muc: "%INSTALL_DIR%"
    goto :fail_exit
)

if exist "%INSTALL_DIR%\tools\video_labeler\launcher.py" if exist "%INSTALL_DIR%\requirements.txt" (
    echo [*] Thu muc da co san ma nguon. Bo qua buoc tai ve.
    goto :check_python
)

:: Try git clone first if git is available
where git >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    echo [*] Dang tai ma nguon bang Git...
    git clone --depth 1 "%REPO_URL%" "%INSTALL_DIR%"
    if exist "%INSTALL_DIR%\requirements.txt" goto :check_python
    echo [!] Git clone khong thanh cong, thu tai bang ZIP...
)

:: Fallback: PowerShell download ZIP & extract
echo [*] Dang tai goi cai dat ZIP tu GitHub...
set "TMP_ZIP=%TEMP%\kttc_fc_labeler_src.zip"
set "TMP_EXT=%TEMP%\kttc_fc_labeler_ext"
if exist "%TMP_ZIP%" del /f /q "%TMP_ZIP%" >nul 2>nul
if exist "%TMP_EXT%" rmdir /s /q "%TMP_EXT%" >nul 2>nul

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%ZIP_URL%' -OutFile '%TMP_ZIP%' -UseBasicParsing; Expand-Archive -Path '%TMP_ZIP%' -DestinationPath '%TMP_EXT%' -Force } catch { exit 1 }"

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [LOI] Khong the tai ma nguon tu Internet.
    echo       Vui long copy ca thu muc du an va chay lai CAI_DAT_LABELER.bat ben trong thu muc do.
    goto :fail_exit
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$sub = Get-ChildItem -Path '%TMP_EXT%' -Directory | Select-Object -First 1; if (-not $sub) { exit 1 }; Copy-Item -Path (Join-Path $sub.FullName '*') -Destination '%INSTALL_DIR%' -Recurse -Force"

if exist "%TMP_ZIP%" del /f /q "%TMP_ZIP%" >nul 2>nul
if exist "%TMP_EXT%" rmdir /s /q "%TMP_EXT%" >nul 2>nul

if not exist "%INSTALL_DIR%\requirements.txt" (
    echo [LOI] Khong tim thay file requirements.txt sau khi giai nen.
    goto :fail_exit
)

:check_python
cd /d "%INSTALL_DIR%"
echo.
echo [1/5] Kiem tra Python (uu tien 3.12 / 3.11 / 3.10)...

set "PY_CMD="
for %%V in (3.12 3.11 3.10 3.13) do (
    py -%%V --version >nul 2>nul
    if !ERRORLEVEL! EQU 0 (
        set "PY_CMD=py -%%V"
        goto :python_found
    )
)

where python >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    python -c "import sys; assert sys.version_info >= (3, 8)" >nul 2>nul
    if !ERRORLEVEL! EQU 0 (
        set "PY_CMD=python"
        goto :python_found
    )
)

echo [!] May chua co Python 3.8+ (hoac chua them vao PATH).
set "ASK_PY="
set /p "ASK_PY=Ban co muon tu dong cai dat Python 3.12 qua winget khong? (Y/N, mac dinh Y): "
if /I "%ASK_PY%"=="N" goto :manual_python

where winget >nul 2>nul
if %ERRORLEVEL% NEQ 0 goto :manual_python

echo [*] Dang cai dat Python 3.12...
winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
if %ERRORLEVEL% NEQ 0 goto :manual_python

py -3.12 --version >nul 2>nul
if %ERRORLEVEL% EQU 0 (
    set "PY_CMD=py -3.12"
    goto :python_found
)

set "LOCAL_PY312=%LocalAppData%\Programs\Python\Python312\python.exe"
if exist "%LOCAL_PY312%" (
    set "PY_CMD="%LOCAL_PY312%""
    goto :python_found
)

:manual_python
echo.
echo [LOI] Chua co Python hop le. Dang mo trang tai Python 3.12...
start "" "https://www.python.org/downloads/windows/"
echo       Hay cai Python 3.12 (nho tich "Add python.exe to PATH"), sau do chay lai file nay.
goto :fail_exit

:python_found
for /f "delims=" %%I in ('%PY_CMD% -c "import sys; print(sys.version.split()[0])"') do set "PY_VER=%%I"
echo     -> Da chon Python %PY_VER% (%PY_CMD%)

:: 2. Create virtual environment
echo.
echo [2/5] Thiet lap moi truong ao (.venv)...
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv .venv
    if !ERRORLEVEL! NEQ 0 (
        echo [LOI] Khong tao duoc moi truong ao .venv.
        goto :fail_exit
    )
) else (
    echo     -> Da co san .venv, giu nguyen.
)

set "VENV_PY=%INSTALL_DIR%\.venv\Scripts\python.exe"

:: 3. Install dependencies
echo.
echo [3/5] Cai dat thu vien tu requirements.txt (co the mat 1-2 phut)...
"%VENV_PY%" -m pip install --upgrade pip >nul 2>nul
"%VENV_PY%" -m pip install -r requirements.txt
if %ERRORLEVEL% NEQ 0 (
    echo [LOI] Cai dat thu vien that bai. Kiem tra ket noi mang va thu lai.
    goto :fail_exit
)

echo [*] Kiem tra cac thu vien cot loi...
"%VENV_PY%" -c "import flask, cv2, PIL, imageio_ffmpeg; print('    -> OK: Flask', flask.__version__, '| OpenCV', cv2.__version__)"
if %ERRORLEVEL% NEQ 0 (
    echo [LOI] Thu vien cai dat chua day du.
    goto :fail_exit
)

:: 4. Prepare folders & optional remote config
echo.
echo [4/5] Chuan bi thu muc lam viec (VIDEO, KET_QUA)...
if not exist "VIDEO" mkdir "VIDEO"
if not exist "KET_QUA" mkdir "KET_QUA"

if not exist "remote_config.json" (
    echo.
    echo [Tuy chon] Cau hinh dong bo Web KTTC_FC (nhan Enter de bo qua, co the cai sau trong app):
    set "CFG_URL="
    set "CFG_KEY="
    set /p "CFG_URL=  - Server URL (VD: https://kttc.example.com): "
    if not "!CFG_URL!"=="" (
        set /p "CFG_KEY=  - API Key (x-labeler-key): "
        powershell -NoProfile -ExecutionPolicy Bypass -Command ^
          "$obj = @{ server_url = $env:CFG_URL.Trim().TrimEnd('/'); api_key = $env:CFG_KEY.Trim(); selected_annotator_id = ''; cleanup_after_upload = $false }; $obj | ConvertTo-Json | Set-Content -Path 'remote_config.json' -Encoding UTF8"
        echo     -> Da luu remote_config.json
    )
)

:: 5. Create Desktop shortcut
echo.
echo [5/5] Tao shortcut ngoai Desktop...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$desk = [Environment]::GetFolderPath('Desktop'); if (-not $desk) { $desk = Join-Path $env:USERPROFILE 'Desktop' }; $lnkPath = Join-Path $desk 'KTTC_FC Video Labeler.lnk'; $ws = New-Object -ComObject WScript.Shell; $sc = $ws.CreateShortcut($lnkPath); $sc.TargetPath = '%INSTALL_DIR%\CHAY_LABELER_DESKTOP.bat'; $sc.WorkingDirectory = '%INSTALL_DIR%'; $sc.Description = 'Mo cong cu gan nhan video KTTC_FC'; $sc.Save(); Write-Host ('    -> Da tao shortcut: ' + $lnkPath)"

echo.
echo ===============================================================
echo   CAI DAT THANH CONG!
echo   - Thu muc ung dung: %INSTALL_DIR%
echo   - Shortcut Desktop: KTTC_FC Video Labeler
echo ===============================================================
echo.

set "RUN_NOW="
set /p "RUN_NOW=Ban co muon mo ung dung ngay bay gio khong? (Y/N, mac dinh Y): "
if /I not "%RUN_NOW%"=="N" (
    start "" "%INSTALL_DIR%\CHAY_LABELER_DESKTOP.bat"
)
exit /b 0

:fail_exit
echo.
echo Cai dat chua hoan tat. Nhan phim bat ky de dong cua so...
pause >nul
exit /b 1
