#!/bin/bash
# Prepares Python, then starts ErrorEngine. The settings of the first start, the log, the address to open and the
# options (start.sh --help) are up to serve.py
cd "$(dirname "$0")" || exit 1

if [ ! -d venv ]; then
    if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
        echo "[ERROR] ErrorEngine needs Python 3.11+. Install it, e.g. with: sudo apt install python3 python3-venv"
        echo "If it is there under another name, first run: python3.12 -m venv venv (with its version)"
        exit 1
    fi
    echo "[INFO] Creating the virtual environment..."
    # One left half made would look ready at the next start
    python3 -m venv venv || { rm -rf venv; exit 1; }
fi

# The second file, if it exists, is your own choice of database drivers
drivers=requirements-drivers.txt
[ -f requirements-override.txt ] && drivers=requirements-override.txt
echo "[INFO] Checking the dependencies: the first time takes a few minutes..."
if ! venv/bin/python -m pip install -r requirements.txt -r $drivers --quiet --disable-pip-version-check; then
    echo "[ERROR] The dependencies are not all installed: the reason is above."
    exit 1
fi

exec venv/bin/python serve.py --ask-password "$@"
