#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${CCDASH_DATA_DIR:-$HOME/.local/share/ccdash}"
PID_FILE="$DATA_DIR/web.pid"
LOG_FILE="$DATA_DIR/web.log"
HOST="${CCDASH_WEB_HOST:-127.0.0.1}"
PORT="${CCDASH_WEB_PORT:-18799}"
PY_BIN="$ROOT_DIR/.venv/bin/python"

mkdir -p "$DATA_DIR"

is_running() {
  if [ -f "$PID_FILE" ]; then
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

start_svc() {
  if is_running; then
    echo "[CCDash Web] 已在运行 (PID $(cat "$PID_FILE"), http://$HOST:$PORT)"
    return 0
  fi
  setsid nohup "$PY_BIN" -m ccdash.cli web --host "$HOST" --port "$PORT" >>"$LOG_FILE" 2>&1 </dev/null &
  echo $! > "$PID_FILE"
  for _ in $(seq 1 25); do
    if curl -fsS "http://$HOST:$PORT/api/health" >/dev/null 2>&1; then
      echo "[CCDash Web] 已启动 (PID $(cat "$PID_FILE"), http://$HOST:$PORT)"
      return 0
    fi
    sleep 0.2
  done
  echo "[CCDash Web] 启动超时，请检查日志: $LOG_FILE" >&2
  return 1
}

stop_svc() {
  if is_running; then
    local pid
    pid="$(cat "$PID_FILE")"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
      if ! kill -0 "$pid" 2>/dev/null; then
        break
      fi
      sleep 0.1
    done
    rm -f "$PID_FILE"
    echo "[CCDash Web] 已停止 (PID $pid)"
  else
    rm -f "$PID_FILE"
    echo "[CCDash Web] 当前未运行"
  fi
}

status_svc() {
  if is_running; then
    echo "[CCDash Web] 运行中 (PID $(cat "$PID_FILE"), http://$HOST:$PORT)"
    curl -fsS "http://$HOST:$PORT/api/health" || true
    echo
  else
    echo "[CCDash Web] 未运行"
    return 1
  fi
}

case "${1:-status}" in
  start) start_svc ;;
  stop) stop_svc ;;
  restart) stop_svc; start_svc ;;
  status) status_svc ;;
  *) echo "用法: $0 {start|stop|restart|status}" >&2; exit 2 ;;
esac
