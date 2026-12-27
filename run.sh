#!/usr/bin/env bash
# Sets up and runs the service on a Mac (Apple Silicon) or a Linux / Windows PC, with or without an NVIDIA card.
#
#   ./run.sh deploy     first time, and after an update: Python, packages, models, .env, then start
#   ./run.sh start      start in the background (sets everything up if that was never done)
#   ./run.sh stop
#   ./run.sh restart
#   ./run.sh status
#   ./run.sh logs       follow the log, Ctrl+C to leave
#
# On Windows run it in Git Bash or WSL. Everything is kept in this folder; delete the folder and it is gone.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

WHEELS=https://abetlen.github.io/llama-cpp-python/whl
PID_FILE=logs/service.pid
OUT=logs/service.out
export UV_PYTHON_INSTALL_DIR=$PWD/.tools/python
PY=.venv/bin/python
OS=$(uname -s)
case $OS in MINGW*|MSYS*|CYGWIN*) OS=Windows PY=.venv/Scripts/python.exe ;; esac

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- set up

get_uv() {                                 # uv brings its own Python, so none has to be installed
  UV=$(command -v uv || echo "$PWD/.tools/uv")
  [ -x "$UV" ] && return
  say "Getting uv, the installer for Python and packages"
  if command -v curl >/dev/null; then curl -LsSf https://astral.sh/uv/install.sh; else wget -qO- https://astral.sh/uv/install.sh; fi |
    env UV_UNMANAGED_INSTALL="$PWD/.tools" sh
  [ -x "$UV" ] || UV=$UV.exe
}

pip() { "$UV" pip install --python "$PY" --no-deps "$@"; }

cuda_version() {                           # the newest CUDA the NVIDIA driver can run, empty without a card
  command -v nvidia-smi >/dev/null && nvidia-smi 2>/dev/null | sed -n 's/.*CUDA[A-Za-z ]*Version: *\([0-9]*\).*/\1/p' | head -1 || true
}

cuda_libraries() {                         # they come as packages: tell the system where they are
  local d
  for d in "$PWD"/.venv/lib/python3*/site-packages/nvidia/*/lib "$PWD"/.venv/Lib/site-packages/nvidia/*/bin; do
    [ -d "$d" ] || continue
    export LD_LIBRARY_PATH="$d${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" PATH="$d:$PATH"
  done
}

engine() {                                 # llama-cpp-python runs the handwriting model
  local cuda
  if [ "$OS" = Darwin ]; then
    pip llama-cpp-python==0.3.38 --extra-index-url $WHEELS/metal
    return
  fi
  cuda=$(cuda_version)
  if [ "${cuda:-0}" -ge 12 ]; then
    say "NVIDIA card found: getting the CUDA build, about 2.5 GB"
    pip llama-cpp-python==0.3.37 --only-binary llama-cpp-python --extra-index-url $WHEELS/cu124 &&
      pip "nvidia-cublas-cu12>=12.4,<13" "nvidia-cuda-runtime-cu12>=12.4,<13" && return
    say "The CUDA build does not fit this system (Linux needs glibc 2.35, e.g. Ubuntu 22.04). Using the processor instead"
  elif [ -n "$cuda" ]; then
    say "The NVIDIA driver is too old for CUDA 12. Using the processor; update the driver and run deploy again to use the card"
  fi
  pip llama-cpp-python==0.3.38 --only-binary llama-cpp-python --extra-index-url $WHEELS/cpu
}

setup() {
  [ "$OS-$(uname -m)" != Darwin-x86_64 ] || die "Macs with an Intel processor are not supported."
  mkdir -p -m 700 logs
  get_uv
  if ! "$PY" -c "" 2>/dev/null; then       # none yet, or copied here from another computer
    say "Making the Python environment"
    rm -rf .venv
    "$UV" venv --python 3.11 .venv
  fi
  rm -f .venv/ready
  say "Installing packages"
  pip -r requirements.txt
  if ! engine || ! { cuda_libraries; "$PY" -c "import llama_cpp as l; print('Handwriting model runs on the', 'graphics card' if l.llama_supports_gpu_offload() else 'processor')" 2>logs/engine.out; }; then
    tail -3 logs/engine.out >&2 || true
    "$UV" pip uninstall --python "$PY" llama-cpp-python 2>/dev/null || true          # half an engine would break the service
    say "WARNING: no handwriting model on this computer, see above. Digital and scanned files work"
  fi
  if [ ! -f .env ]; then
    (umask 077; sed "s|^API_KEY=.*|API_KEY=$("$PY" -c 'import secrets; print(secrets.token_urlsafe(32))')|" .env.example > .env)
    say "Made .env with a new API key. Add your company names there (OWN_COMPANIES), then: ./run.sh restart"
  fi
  say "Getting the models, 2 GB the first time"
  "$PY" scripts/download_models.py
  touch .venv/ready
}

# ---------------------------------------------------------------- run

url() { "$PY" -c "from app.config import settings as s; print(f'http://127.0.0.1:{s.port}')"; }

answers() { "$PY" -c "import sys, urllib.request as u; u.urlopen(sys.argv[1] + '/health', timeout=2)" "$(url)" 2>/dev/null; }

running() {                                # is it really our service? The number may belong to another program after a reboot
  PID=$(cat "$PID_FILE" 2>/dev/null) && [ -n "$PID" ] || return 1
  if [ "$OS" = Windows ]; then ps -p "$PID" | grep -qi python; else ps -p "$PID" -o args= | grep -q "app\.main"; fi
}

start() {
  [ -f .venv/ready ] || setup
  if running; then say "Already running: $(url)/dashboard"; return; fi
  ! answers || die "Something already answers on $(url). Stop it, or set another PORT in .env."
  cuda_libraries
  mkdir -p -m 700 logs
  nohup "$PY" -m app.main >"$OUT" 2>&1 </dev/null &
  echo $! >"$PID_FILE"
  for _ in $(seq 60); do
    if answers; then say "Running: $(url)/dashboard"; return; fi
    running || break
    sleep 1
  done
  tail -15 "$OUT" >&2
  die "The service did not start, see above."
}

stop() {
  if ! running; then rm -f "$PID_FILE"; say "Not running"; return; fi
  say "Stopping"
  kill "$PID"
  for _ in $(seq 60); do                   # a file that is being read may finish first
    running || { rm -f "$PID_FILE"; say "Stopped"; return; }
    sleep 1
  done
  pkill -9 -P "$PID" 2>/dev/null || true   # unfinished files are read again after the next start
  kill -9 "$PID" 2>/dev/null || true
  rm -f "$PID_FILE"
  say "Stopped by force"
}

case ${1:-} in
  deploy)  setup; stop; start ;;
  start)   start ;;
  stop)    stop ;;
  restart) stop; start ;;
  status)  if running; then say "Running: $(url)/dashboard (process $PID)"; else say "Not running"; exit 1; fi ;;
  logs)    exec tail -n 50 -f logs/app.log ;;
  *)       sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 1 ;;
esac
