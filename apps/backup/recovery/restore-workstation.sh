#!/bin/sh
set -eu
if ! command -v python3 >/dev/null 2>&1; then
 echo "Install Python3 on this recovery computer, then rerun this script." >&2
 exit 1
fi
RECOVERY_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$RECOVERY_DIR/recover.py" device --device workstation "$@"
