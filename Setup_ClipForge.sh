#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
PYTHON="${CLIPFORGE_PYTHON:-python3.11}"
if ! command -v "$PYTHON" >/dev/null; then
  echo 'Python 3.11 is required by the current dependency baseline. Install it and its venv module from a trusted source, or set CLIPFORGE_PYTHON to that interpreter.' >&2; exit 1
fi
"$PYTHON" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 11))' || { echo 'Select Python 3.11.' >&2; exit 1; }
exec "$PYTHON" setup_environment.py --project . --install --install-tzdata "$@"
