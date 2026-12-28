@echo off
setlocal
rem Rebuild 文件分块器.exe from 文件分块器.py in the same folder.
cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>nul
if %errorlevel% equ 0 set "PY_CMD=py -3"
if not defined PY_CMD (
    where python >nul 2>nul
    if %errorlevel% equ 0 set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [ERROR] Python 3 not found on this computer. Please install Python 3 first.
    pause
    exit /b 1
)

echo [1/2] Building EXE with PyInstaller...
%PY_CMD% -m PyInstaller --noconfirm --clean --onefile --windowed --name "文件分块器" --distpath "." --workpath "_build_temp" --specpath "_build_temp" "文件分块器.py"
if errorlevel 1 (
    echo [ERROR] PyInstaller failed. Trying to install pyinstaller...
    %PY_CMD% -m pip install pyinstaller
    %PY_CMD% -m PyInstaller --noconfirm --clean --onefile --windowed --name "文件分块器" --distpath "." --workpath "_build_temp" --specpath "_build_temp" "文件分块器.py"
)

if exist "_build_temp" rd /s /q "_build_temp"
echo [2/2] Done.
pause
