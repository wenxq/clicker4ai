#!/usr/bin/env bash
# testrun.sh — run a second Clicker4AI from this checkout, beside the
# installed one. Its own data dir, its own port, no shared sessions/devices.
#
#   ./testrun.sh [start|stop|restart|status|logs|pair]
#
# Settings live in env.sh beside this script (port, data dir, folder, tmux
# session); the defaults below apply only if a variable is not set there.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
[ -f "$ROOT/env.sh" ] && . "$ROOT/env.sh"
SESSION="${C4AI_DEV_SESSION:-clicker4ai-dev}"
HOST="${C4AI_DEV_HOST:-0.0.0.0}"
PORT="${C4AI_DEV_PORT:-18780}"
DATA="${C4AI_DEV_DATA_DIR:-$HOME/.clicker4ai-dev}"
ROOTDIR="${C4AI_DEV_ROOT:-$HOME/devop}"
LOG="$DATA/serve.log"

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "missing: $1"; }

[ "$PORT" = "8780" ] && die "refusing the default port 8780; pick C4AI_DEV_PORT"
[ "$PORT" != "35000" ] || die "port 35000 is the installed server; pick another"

# config.json: keep other keys, pin this instance's host/port/folder
ensure_config() {
  mkdir -p "$DATA" "$ROOTDIR"
  chmod 700 "$DATA"
  C4AI_DATA_DIR="$DATA" uv run --project "$ROOT" python - "$HOST" "$PORT" "$ROOTDIR" <<'PY'
import json, os, pathlib, sys
p = pathlib.Path(os.environ["C4AI_DATA_DIR"]) / "config.json"
cfg = json.loads(p.read_text()) if p.exists() else {}
cfg["host"] = sys.argv[1]
cfg["port"] = int(sys.argv[2])
cfg.setdefault("allowed_roots", [sys.argv[3]])
p.write_text(json.dumps(cfg, indent=2) + "\n")
os.chmod(p, 0o600)
PY
}

start() {
  need uv; need tmux; need curl
  ensure_config
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    log "tmux session '$SESSION' already running"
  else
    printf '\n===== %s start =====\n' "$(date '+%F %T')" >> "$LOG"
    # env -u GEMINI_API_KEY: testing hides the Google provider's paid models;
    # tmux would otherwise pass the tmux server's environment through.
    tmux new-session -d -s "$SESSION" \
      "cd '$ROOT'; export C4AI_DATA_DIR='$DATA' PYTHONUNBUFFERED=1; \
       exec env -u GEMINI_API_KEY uv run python -m clicker4ai serve --host '$HOST' --port '$PORT' \
       --no-qr --no-pair >> '$LOG' 2>&1"
    log "started tmux session '$SESSION' (log: $LOG)"
  fi
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    curl -s -o /dev/null --max-time 1 "http://127.0.0.1:$PORT/api/state" && break
    sleep 1
  done
  tmux has-session -t "$SESSION" 2>/dev/null || die "did not stay up; see $LOG"
  local lan
  lan=$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^192\.168\.' | head -n1 || true)
  log "local:  http://127.0.0.1:$PORT"
  [ -n "${lan:-}" ] && log "phone:  http://$lan:$PORT"
  log "pair:   $0 pair   (data: $DATA)"
}

pair() {
  need uv
  ensure_config
  cd "$ROOT"
  C4AI_DATA_DIR="$DATA" uv run python -m clicker4ai pair --all-roots --no-passkey --no-qr
}

stop() {
  if tmux has-session -t "$SESSION" 2>/dev/null; then
    tmux kill-session -t "$SESSION"
    log "stopped '$SESSION'"
  else
    log "'$SESSION' is not running"
  fi
}

status() {
  if tmux has-session -t "$SESSION" 2>/dev/null; then log "tmux: running"; else log "tmux: stopped"; fi
  ss -ltn 2>/dev/null | grep -E ":$PORT\b" || log "port $PORT not listening"
}

logs() {
  [ -f "$LOG" ] || die "no log yet: $LOG"
  exec tail -n 200 -F "$LOG"
}

case "${1:-start}" in
  start|up)  start ;;
  pair)      pair ;;
  stop|down) stop ;;
  restart)   stop || true; sleep 1; start ;;
  status)    status ;;
  logs)      logs ;;
  *) echo "usage: $0 [start|stop|restart|status|pair|logs]" >&2; exit 2 ;;
esac
