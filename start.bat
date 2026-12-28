@echo off
REM Prepares Python, then starts ErrorEngine: the settings of the first start, the log and the address to open are up to
REM serve.py
setlocal
cd /d "%~dp0"

if exist venv goto dependencies

py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))"
if errorlevel 1 (
    echo [ERROR] ErrorEngine needs Python 3.11+. Install it from https://python.org, with the "py launcher".
    pause
    exit /b 1
)
echo [INFO] Creating the virtual environment...
py -3 -m venv venv
if errorlevel 1 (
    REM One left half made would pass for ready at the next start
    rmdir /s /q venv
    pause
    exit /b 1
)

:dependencies
echo [INFO] Checking the dependencies, the first time takes a few minutes...
venv\Scripts\python.exe -m pip install -r requirements.txt --quiet --disable-pip-version-check
if errorlevel 1 (
    echo [ERROR] The dependencies are not all installed: the reason is above.
    pause
    exit /b 1
)

venv\Scripts\python.exe serve.py --ask-password

pause
