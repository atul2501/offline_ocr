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
# On Windows: "run deploy" and so on (run.cmd), or this file in Git Bash or WSL. Everything is kept in this folder; delete the folder and it is gone.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

WHEELS=https://abetlen.github.io/llama-cpp-python/whl
PID_FILE=logs/service.pid
OUT=logs/service.out
LOG=logs/deploy.log
export UV_PYTHON_INSTALL_DIR=$PWD/.tools/python UV_CACHE_DIR=$PWD/.tools/cache
PY=.venv/bin/python
OS=$(uname -s)
case $OS in MINGW*|MSYS*|CYGWIN*) OS=Windows PY=.venv/Scripts/python.exe ;; esac

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

# ---------------------------------------------------------------- progress

DONE=0 STEP="" PAINTER="" NOTES="" CANCELLED=""
exec 3>&1                                  # the terminal, while the output of a step goes to the log

bar() {                                    # PERCENT TEXT
  if [ -t 3 ]; then
    local full=$(($1 / 4))
    printf '\r\033[K[%s%s] %3d%%  %d:%02d  %s' "$(printf '%*s' "$full" '' | tr ' ' '#')" "$(printf '%*s' $((25 - full)) '' | tr ' ' '.')" "$1" $((SECONDS / 60)) $((SECONDS % 60)) "$2" >&3
  else
    printf '%3d%%  %s\n' "$1" "$2" >&3
  fi
}

paint() {                                  # moves the bar from DONE towards UNTIL while the downloads fill FOLDER up to MB
  local until=$1 folder=$2 mb=$3 now at=$DONE
  while kill -0 $$ 2>/dev/null; do
    now=$(du -sk "$folder" 2>/dev/null | cut -f1 || true)
    now=$((DONE + (until - DONE) * ${now:-0} / 1024 / mb))
    [ "$now" -lt "$until" ] || now=$((until - 1))
    [ "$now" -le "$at" ] || at=$now
    bar "$at" "$STEP"
    sleep 1
  done
}

unpaint() {
  [ -z "$PAINTER" ] || { kill "$PAINTER" && wait "$PAINTER"; } 2>/dev/null || true
  PAINTER=""
}

step() {                                   # UNTIL FOLDER MB TEXT COMMAND...
  local until=$1 folder=$2 mb=$3 result
  STEP=$4
  shift 4
  bar "$DONE" "$STEP"
  if [ -t 3 ]; then paint "$until" "$folder" "$mb" & PAINTER=$!; fi
  "$@" >>"$LOG" 2>&1
  result=$?
  unpaint
  DONE=$until
  return $result
}

note() { NOTES="$NOTES$*"$'\n'; }           # shown under the bar at the end

stopped() {                                # leaving before 100%
  exec >&3 2>&1                            # the step that failed may still write to the log
  unpaint
  printf '\n' >&3
  say "Stopped at: $STEP"
  [ -n "$CANCELLED" ] || tail -15 "$LOG"
  say "Run ./run.sh deploy again: it goes on where it stopped. The whole log is in $LOG"
}

# ---------------------------------------------------------------- set up

get_uv() {                                 # uv brings its own Python, so none has to be installed
  UV=$(command -v uv || echo "$PWD/.tools/uv")
  [ -x "$UV" ] && return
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

environment() {
  "$PY" -c "" 2>/dev/null && return        # none yet, or copied here from another computer
  rm -rf .venv
  "$UV" venv --python 3.11 .venv
}

engine() {                                 # llama-cpp-python runs the handwriting model
  if [ "$OS" = Darwin ]; then
    pip llama-cpp-python==0.3.38 --extra-index-url $WHEELS/metal
    return
  fi
  if [ "${CUDA:-0}" -ge 12 ]; then
    pip llama-cpp-python==0.3.37 --only-binary llama-cpp-python --extra-index-url $WHEELS/cu124 &&
      pip "nvidia-cublas-cu12>=12.4,<13" "nvidia-cuda-runtime-cu12>=12.4,<13" "nvidia-cuda-nvrtc-cu12>=12.4,<13" && return
    note "The CUDA build does not fit this system (Linux needs glibc 2.35, e.g. Ubuntu 22.04). Using the processor instead"
  elif [ -n "$CUDA" ]; then
    note "The NVIDIA driver is too old for CUDA 12. Using the processor; update the driver and run deploy again to use the card"
  fi
  pip llama-cpp-python==0.3.38 --only-binary llama-cpp-python --extra-index-url $WHEELS/cpu
}

tested_engine() {
  local place
  engine && cuda_libraries && place=$("$PY" -c "import llama_cpp as l; print('graphics card' if l.llama_supports_gpu_offload() else 'processor', end='')") &&
    note "The handwriting model runs on the $place" && return
  "$UV" pip uninstall --python "$PY" llama-cpp-python || true          # half an engine would break the service
  note "WARNING: no handwriting model on this computer, see $LOG. Digital and scanned files work"
}

settings() {
  local key
  [ -f .env ] || (umask 077; cp .env.example .env)
  if ! grep -q "^API_KEY=[\"' ]*[^\"'[:space:]]" .env; then       # empty, or no such line
    key=$("$PY" -c "import secrets; print(secrets.token_urlsafe(32), end='')")
    grep -q "^API_KEY=" .env || printf '\nAPI_KEY=\n' >> .env
    sed -i.bak "s|^API_KEY=.*|API_KEY=$key|" .env
    rm .env.bak
    note "Put a new API key into .env. Add your company names there too (OWN_COMPANIES), then: ./run.sh restart"
  fi
  "$PY" -c "from app.config import settings as s; raise SystemExit(len(s.api_key) < 16)" ||
    die "Add your API key: open the file .env and write   API_KEY=your-key   with at least 16 letters or numbers.
       Or leave it empty (API_KEY=) and one is made for you. Then run the same command again."
}

deploy() {
  [ "$OS-$(uname -m)" != Darwin-x86_64 ] || die "Macs with an Intel processor are not supported."
  local packages=35 engine=40 mb=500       # sizes of .tools and models after each step, measured. With a card the engine is the biggest
  CUDA=$(cuda_version)
  if [ "${CUDA:-0}" -ge 12 ]; then packages=20 engine=60 mb=9000; [ "$OS" != Windows ] || mb=3700; fi
  mkdir -p -m 700 logs .tools models
  : >"$LOG"
  trap stopped EXIT
  trap 'CANCELLED=1; exit 130' INT         # Ctrl+C ends everything, not only the step
  step 5 .tools 60 "Getting the installer" get_uv
  step 10 .tools 100 "Getting Python" environment
  rm -f .venv/ready
  step $packages .tools 480 "Installing the packages" pip -r requirements.txt
  step $packages .tools 480 "Writing the settings" settings          # before the big downloads: a wrong .env shows at once
  step $engine .tools $mb "Installing the handwriting engine" tested_engine
  step 95 models 1870 "Downloading the models" "$PY" scripts/download_models.py
  touch .venv/ready
  step 100 logs 1000 "Starting the service" restart
  trap - EXIT INT
  bar 100 "Done"
  printf '\n%s' "$NOTES"
  say "Running: $(url)/dashboard"
}

# ---------------------------------------------------------------- run

url() { "$PY" -c "from app.config import settings as s; print(f'http://127.0.0.1:{s.port}', end='')"; }

answers() { "$PY" -c "import sys, urllib.request as u; u.urlopen(sys.argv[1] + '/health', timeout=2)" "$(url)" 2>/dev/null; }

running() {                                # is it really our service? The number may belong to another program after a reboot
  PID=$(cat "$PID_FILE" 2>/dev/null) && [ -n "$PID" ] || return 1
  if [ "$OS" = Windows ]; then ps -p "$PID" | grep -qi python; else ps -p "$PID" -o args= | grep -q "app\.main"; fi
}

start() {
  [ -f .venv/ready ] || { deploy; return; }
  if running; then say "Already running: $(url)/dashboard"; return; fi
  settings
  ! answers || die "Something already answers on $(url). Stop it, or set another PORT in .env."
  cuda_libraries
  mkdir -p -m 700 logs
  nohup "$PY" -m app.main >"$OUT" 2>&1 </dev/null 3>&- &
  echo $! >"$PID_FILE"
  for _ in $(seq 60); do
    if answers; then printf '%s' "$NOTES"; say "Running: $(url)/dashboard"; return; fi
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

restart() { stop; start; }

case ${1:-} in
  deploy)  deploy ;;
  start)   start ;;
  stop)    stop ;;
  restart) restart ;;
  status)  if running; then say "Running: $(url)/dashboard (process $PID)"; else say "Not running"; exit 1; fi ;;
  logs)    exec tail -n 50 -f logs/app.log ;;
  *)       sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 1 ;;
esac
