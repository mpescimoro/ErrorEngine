@echo off
REM Prepares Python, then starts ErrorEngine. The settings of the first start, the log, the address to open and the
REM options (start.bat --help) are up to serve.py. Without options it may have been opened with a double click: it waits
REM for a key before the window closes
setlocal
cd /d "%~dp0"

if exist venv goto dependencies

py -3 -c "import sys; sys.exit(sys.version_info < (3, 11))"
if errorlevel 1 (
    echo [ERROR] ErrorEngine needs Python 3.11+. Install it from https://www.python.org/downloads/ and try again.
    if "%~1"=="" pause
    exit /b 1
)
echo [INFO] Creating the virtual environment...
py -3 -m venv venv
if errorlevel 1 (
    REM One left half made would look ready at the next start
    rmdir /s /q venv
    if "%~1"=="" pause
    exit /b 1
)

:dependencies
REM The second file, if it exists, is your own choice of database drivers
set DRIVERS=requirements-drivers.txt
if exist requirements-override.txt set DRIVERS=requirements-override.txt
echo [INFO] Checking the dependencies: the first time takes a few minutes...
venv\Scripts\python.exe -m pip install -r requirements.txt -r %DRIVERS% --quiet --disable-pip-version-check
if errorlevel 1 (
    echo [ERROR] The dependencies are not all installed: the reason is above.
    if "%~1"=="" pause
    exit /b 1
)

venv\Scripts\python.exe serve.py --ask-password %*
if not "%~1"=="" exit /b %errorlevel%
pause
