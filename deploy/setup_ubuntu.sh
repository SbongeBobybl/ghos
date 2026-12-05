#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip g++ nginx
python3 -m venv .venv_server
.venv_server/bin/python -m pip install --upgrade pip wheel
.venv_server/bin/python -m pip install -r requirements/runtime.txt -r requirements/server.txt

# Full day-ahead LSTM support. If the newest wheel is unavailable for the
# server's Python version, use a Python version supported by the project wheel.
.venv_server/bin/python -m pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.13.0+cpu" || \
.venv_server/bin/python -m pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.12.1+cpu"

bash deploy/build_linux_engine.sh
mkdir -p var
printf '\nSetup complete. Test with: bash deploy/start_server.sh\n'
