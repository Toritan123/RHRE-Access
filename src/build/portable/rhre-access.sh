#!/bin/sh
# RHRE Access を起動します(Linux)。 / Starts RHRE Access on Linux.
cd "$(dirname "$0")" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "RHRE AccessにはPython 3が必要です。パッケージマネージャーで python3 と python3-venv を入れてください。"
  echo "RHRE Access needs Python 3. Install python3 and python3-venv with your package manager."
  exit 1
fi
exec python3 app/start.py "$@"
