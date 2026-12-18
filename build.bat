@echo off
REM ============================================================
REM  MyAIShell one-click rebuild script
REM  Double-click to regenerate dist\MyAIShell.exe
REM  Requires: .venv virtualenv with pyinstaller at project root
REM ============================================================
cd /d "%~dp0."

echo [1/3] Stopping any running MyAIShell process that locks dist\MyAIShell.exe ...
taskkill /F /IM MyAIShell.exe >nul 2>&1
if errorlevel 1 (
    echo       No running MyAIShell process, skip
) else (
    timeout /t 1 >nul
    echo       Old process terminated
)

echo [2/3] Running PyInstaller with MyAIShell.spec ...
.venv\Scripts\python.exe -m PyInstaller MyAIShell.spec --noconfirm --distpath dist --workpath build
if errorlevel 1 (
    echo.
    echo Build failed. Check the error above.
    pause
    exit /b 1
)

echo [3/3] Done. Output: dist\MyAIShell.exe
pause
