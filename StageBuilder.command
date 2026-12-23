#!/bin/bash
# Double-click to start StageBuilder. First run sets up its own Python environment (a few minutes).
cd "$(dirname "$0")"
PY=""
for c in /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3 /usr/bin/python3; do
  if [ -x "$c" ] && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10 or newer is needed. Install it with:  brew install python@3.12"
  read -n 1 -s -r -p "Press any key to close"; exit 1
fi
if [ ! -x .venv/bin/python ] || [ requirements.txt -nt .venv/.installed ]; then
  echo "Setting up StageBuilder (first run only)..."
  "$PY" -m venv .venv || exit 1
  .venv/bin/python -m pip install --upgrade pip -q
  .venv/bin/python -m pip install -r requirements.txt -q || { echo "Install failed"; read -n 1 -s -r; exit 1; }
  touch .venv/.installed
fi
echo "StageBuilder is running at http://127.0.0.1:${SB_PORT:-8765}  (close this window to stop it)"
exec .venv/bin/python -m stagebuilder.server --open
