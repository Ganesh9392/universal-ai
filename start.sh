#!/usr/bin/env bash
# One-command local start (Linux / macOS).
# First run: creates the Python venv, installs backend and frontend dependencies, and creates backend/.env.
# Every run: starts the backend and the frontend; Ctrl+C stops both.
# Usage: ./start.sh   (SKIP_KEY_PROMPT=1 to skip the optional Groq key question)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND="$ROOT/backend"; FRONTEND="$ROOT/frontend"
BACKEND_PORT="${BACKEND_PORT:-8000}"; FRONTEND_PORT="${FRONTEND_PORT:-5173}"
step() { printf '\033[36m==> %s\033[0m\n' "$1"; }
die() { printf '\033[31mERROR: %s\033[0m\n' "$1" >&2; exit 1; }
hash_file() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

PY=""
for c in python3 python; do
  if command -v "$c" >/dev/null && [ "$("$c" -c 'import sys; print(sys.version_info >= (3, 12))' 2>/dev/null)" = "True" ]; then PY="$c"; break; fi
done
[ -n "$PY" ] || die "Python 3.12 or newer is required (on Debian/Ubuntu also install python3-venv)."
command -v node >/dev/null || die "Node.js 20 or newer is required (https://nodejs.org/)."
[ "$(node -p "process.versions.node.split('.')[0]")" -ge 20 ] || die "Node.js 20 or newer is required."

VENV_PY="$BACKEND/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then step "Creating Python virtual environment"; "$PY" -m venv "$BACKEND/.venv"; fi
REQ_HASH="$(hash_file "$BACKEND/requirements.txt")"
if [ "$(cat "$BACKEND/.venv/requirements.sha256" 2>/dev/null)" != "$REQ_HASH" ]; then
  step "Installing backend dependencies (first run takes a few minutes)"
  "$VENV_PY" -m pip install --disable-pip-version-check -q --upgrade pip
  "$VENV_PY" -m pip install --disable-pip-version-check -q -r "$BACKEND/requirements.txt"
  echo "$REQ_HASH" > "$BACKEND/.venv/requirements.sha256"
fi

if [ ! -f "$BACKEND/.env" ]; then
  KEY=""
  if [ -z "${SKIP_KEY_PROMPT:-}" ] && [ -t 0 ]; then
    echo; echo "Optional: paste a Groq API key to use an LLM (free key: https://console.groq.com/keys)."
    echo "Press Enter to skip; the built-in rules engine is used instead. You can add it later in backend/.env."
    read -r -p "Groq API key: " KEY || true
  fi
  umask 077
  printf '%s\n' "# Local settings. This file is git-ignored: never commit it." "HOSTED_LLM_API_KEY=$KEY" \
    "HOSTED_LLM_BASE_URL=https://api.groq.com/openai/v1" "HOSTED_LLM_MODEL=openai/gpt-oss-120b" "ANTHROPIC_API_KEY=" > "$BACKEND/.env"
  step "Created backend/.env"
fi

LOCK_HASH="$(hash_file "$FRONTEND/package-lock.json")"
if [ "$(cat "$FRONTEND/node_modules/.lock.sha256" 2>/dev/null)" != "$LOCK_HASH" ]; then
  step "Installing frontend dependencies"
  (cd "$FRONTEND" && npm ci --no-audit --no-fund)
  echo "$LOCK_HASH" > "$FRONTEND/node_modules/.lock.sha256"
fi

step "Starting backend on http://127.0.0.1:$BACKEND_PORT"
(cd "$BACKEND" && exec "$VENV_PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$BACKEND_PORT") &
BACKEND_PID=$!
trap 'kill $BACKEND_PID 2>/dev/null || true' EXIT INT TERM
for _ in $(seq 1 90); do
  if "$VENV_PY" -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:$BACKEND_PORT/api/v1/health/live', timeout=2)" 2>/dev/null; then break; fi
  kill -0 "$BACKEND_PID" 2>/dev/null || die "The backend did not start; see the error above."
  sleep 1
done

printf '\n\033[32mOpen http://127.0.0.1:%s  - sign in as admin (or ops, clinician, archivist, viewer) with password ChangeMe!123\033[0m\n' "$FRONTEND_PORT"
echo "Press Ctrl+C to stop."
cd "$FRONTEND"
VITE_BACKEND_URL="http://127.0.0.1:$BACKEND_PORT" npx vite --host 127.0.0.1 --port "$FRONTEND_PORT" --strictPort
