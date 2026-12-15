#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
PYTHON="$PWD/.venv/bin/python"
[[ -x "$PYTHON" ]] || { echo 'Run bash Setup_ClipForge.sh first (native Linux environment required).' >&2; exit 1; }
case "${1:-}" in
  --register) shift; exec "$PYTHON" clipforge_accounts.py register-web --open-browser --launch "$@";;
  --launch) shift; exec "$PYTHON" clipforge_accounts.py launch "$@";;
  --master) shift; exec "$PYTHON" clipforge.py master --port 8772 "$@";;
  '') exec "$PYTHON" clipforge_desktop.py;;
  *) echo 'Usage: bash Start_ClipForge.sh [--register | --launch --workspace PATH | --master]' >&2; exit 2;;
esac
