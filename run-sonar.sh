#!/usr/bin/env bash
# Launcher for the desktop shortcut.
#
# Opens a terminal so the log is visible (the banner and the "draft requested"
# lines are part of the demo), keeps the window open if anything fails, and
# resolves its own directory so it works no matter where it is invoked from.

set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE" || exit 1

PY="$HERE/venv/bin/python"

if [[ ! -x "$PY" ]]; then
  echo "No venv at $PY"
  echo "Create it with:  python3 -m venv venv && ./venv/bin/pip install -r requirements.txt"
  read -r -p "Press Enter to close…"
  exit 1
fi

# Warn rather than fail: --fast still demos the whole UI without the model.
if ! "$PY" - <<'PYCHK' 2>/dev/null
import socket, sys
from urllib.parse import urlparse
try:
    from llm_server.client import BASE_URL
except Exception:
    sys.exit(0)
u = urlparse(BASE_URL if "//" in BASE_URL else "http://" + BASE_URL)
s = socket.socket(); s.settimeout(2)
sys.exit(0 if s.connect_ex((u.hostname, u.port or 80)) == 0 else 1)
PYCHK
then
  echo "⚠  The model host looks unreachable — drafting may fall back to stubs."
  echo "   (Use --fast to skip the model entirely.)"
  echo
fi

"$PY" -m agent.live "$@"
STATUS=$?

echo
if [[ $STATUS -ne 0 ]]; then
  echo "Sonar exited with status $STATUS."
else
  echo "Sonar closed."
fi
read -r -p "Press Enter to close this window…"
