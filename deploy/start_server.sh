#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
PY="${HGP_SERVER_PYTHON:-$ROOT/.venv_server/bin/python}"
GUNICORN="${HGP_GUNICORN:-$ROOT/.venv_server/bin/gunicorn}"
if [[ ! -x "$PY" || ! -x "$GUNICORN" ]]; then
  echo "Server environment missing. Run deploy/setup_ubuntu.sh first." >&2
  exit 1
fi
mkdir -p var
exec "$GUNICORN" --workers 1 --threads 4 --timeout 900 --keep-alive 5 \
  --bind 127.0.0.1:${PORT:-8000} --access-logfile - --error-logfile - app:app
