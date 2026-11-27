@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo Starting 2GIS dashboard...

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] Python not found. Install Python from https://python.org
    pause
    exit /b 1
)

python -c "import playwright" >nul 2>nul
if errorlevel 1 (
    echo Installing dependencies, please wait...
    pip install playwright beautifulsoup4 requests
    python -m playwright install chromium
)

python dashboard.py
pause
