#!/usr/bin/env bash
# Start the kanban board and open it in the browser. The first run installs what it needs.
#   ./start_kanban.sh [--port 8000] [--no-open] [--rebuild]
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"; OPEN=1; REBUILD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --port) PORT="${2:?--port needs a number}"; shift 2 ;;
    --no-open) OPEN=0; shift ;;
    --rebuild) REBUILD=1; shift ;;
    -h|--help) sed -n '2,3p' "$0" | sed 's/^# *//'; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
  esac
done

VENV=backend/.venv
PY=$VENV/bin/python
say() { printf '%s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
show() { if [ "$OPEN" = 1 ]; then open "$1" 2>/dev/null || xdg-open "$1" >/dev/null 2>&1 || true; fi; }

# ---- already running? ----
if curl -fs -m 2 "http://localhost:$PORT/health" 2>/dev/null | grep -q '"app":"kanban-chat"'; then
  say "The board is already running at http://localhost:$PORT"
  show "http://localhost:$PORT"
  exit 0
fi

# ---- Python packages ----
STAMP="$VENV/.requirements"
if [ ! -x "$PY" ] || ! cmp -s backend/requirements.txt "$STAMP"; then
  say "Installing Python packages (first run takes a minute or two)..."
  if command -v uv >/dev/null 2>&1; then
    [ -x "$PY" ] || uv venv -q --python '>=3.11' "$VENV"
    uv pip install -q --python "$PY" -r backend/requirements.txt
  else
    if [ ! -x "$PY" ]; then
      BASE=""
      for c in python3.13 python3.12 python3.11 python3; do
        if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then BASE="$c"; break; fi
      done
      [ -n "$BASE" ] || die "Python 3.11 or newer is needed. Install it from https://www.python.org/downloads/"
      "$BASE" -m venv "$VENV"
    fi
    "$PY" -m pip install -q --disable-pip-version-check -r backend/requirements.txt
  fi
  cp backend/requirements.txt "$STAMP"
fi

# ---- web page ----
DIST=frontend/dist/index.html
if [ "$REBUILD" = 1 ] || [ ! -f "$DIST" ] || [ -n "$(find frontend/src frontend/public frontend/index.html frontend/package.json -newer "$DIST" 2>/dev/null | head -1)" ]; then
  command -v npm >/dev/null 2>&1 || die "Node.js 20 or newer is needed to build the page. Install it from https://nodejs.org"
  say "Building the web page..."
  ( cd frontend
    if [ ! -d node_modules ] || [ package-lock.json -nt node_modules/.package-lock.json ]; then npm ci --no-fund --no-audit --loglevel=error; fi
    npm run build --silent -- --logLevel warn )
fi

# ---- free port ----
free() { "$PY" - "$1" <<'PYEOF'
import socket, sys
for fam, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
    with socket.socket(fam) as s:
        s.settimeout(1)
        if s.connect_ex((host, int(sys.argv[1]))) == 0:
            sys.exit(1)
PYEOF
}
WANT=$PORT
while ! free "$PORT"; do
  PORT=$((PORT + 1))
  [ "$PORT" -lt $((WANT + 20)) ] || die "No free port between $WANT and $PORT."
done
[ "$PORT" = "$WANT" ] || say "Port $WANT is in use by another program, so using $PORT."
URL="http://localhost:$PORT"

# ---- run ----
"$PY" -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port "$PORT" --log-level warning &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null || true; wait "$SERVER" 2>/dev/null || true' EXIT
trap 'echo; say "Stopped. Your board is saved in the data folder."; exit 0' INT TERM

for _ in $(seq 1 120); do
  curl -fs -m 1 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  kill -0 "$SERVER" 2>/dev/null || die "The server did not start. See the messages above."
  sleep 0.25
done
curl -fs -m 2 "http://127.0.0.1:$PORT/health" >/dev/null || die "The server did not answer in time."

say ""
say "Board and chat:  $URL"
"$PY" - "$PORT" <<'PYEOF' || true
import json, sys, urllib.request
s = json.load(urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/settings", timeout=10))
on = [f"local {s['local']['model']}"] * s["local"]["available"] + [f"cloud {s['cloud']['model']}"] * s["cloud"]["available"]
print("Language model:  " + (", ".join(on) if on else "none connected. Common commands still work; the README shows how to add one."))
PYEOF
say "Press Ctrl+C to stop."
show "$URL"
wait "$SERVER"
