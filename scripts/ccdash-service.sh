#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${CCDASH_DATA_DIR:-$HOME/.local/share/ccdash}"
PID_FILE="$DATA_DIR/web.pid"
LOG_FILE="$DATA_DIR/web.log"
HOST="${CCDASH_WEB_HOST:-0.0.0.0}"
PORT="${CCDASH_WEB_PORT:-}"
PASSWORD="${CCDASH_WEB_PASSWORD:-}"
if [ -x "$ROOT_DIR/runtime/python/bin/python3" ]; then
  PY_BIN="$ROOT_DIR/runtime/python/bin/python3"
else
  PY_BIN="$ROOT_DIR/.venv/bin/python"
fi
UNIT_NAME="ccdash-web.service"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT_FILE="$UNIT_DIR/$UNIT_NAME"

ACTION=""
while [ $# -gt 0 ]; do
  case "$1" in
    --host)
      HOST="$2"
      shift 2
      ;;
    --port|-p)
      PORT="$2"
      shift 2
      ;;
    --password|--pwd)
      PASSWORD="$2"
      shift 2
      ;;
    start|stop|restart|status|logs|install-autostart|remove-autostart)
      ACTION="$1"
      shift
      ;;
    *)
      echo "未知参数: $1" >&2
      echo "用法: $0 {start|stop|restart|status|logs|install-autostart|remove-autostart} [--host 0.0.0.0] [--port 18799] [--password 密码]" >&2
      exit 2
      ;;
  esac
done

ACTION="${ACTION:-status}"
if [ -z "$PORT" ]; then
  if [ -f "$UNIT_FILE" ]; then
    PORT="$(grep -E '^Environment="CCDASH_WEB_PORT=' "$UNIT_FILE" | head -n1 | sed -E 's/.*CCDASH_WEB_PORT=([^"]*)".*/\1/' || true)"
  fi
  PORT="${PORT:-18799}"
fi

mkdir -p "$DATA_DIR"

has_systemd_user() {
  command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1
}

install_autostart() {
  if ! has_systemd_user; then
    echo "[CCDash] 当前环境不可用 systemd --user，跳过开机自启单元安装（仍可使用 start/restart 启动）。"
    return 0
  fi

  mkdir -p "$UNIT_DIR"
  local escaped_pwd
  escaped_pwd="$(printf '%s' "$PASSWORD" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
  cat > "$UNIT_FILE" <<EOF
[Unit]
Description=CCDash Web Service (Claude Code Native Sync)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$ROOT_DIR
Environment="PATH=$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
Environment="TERMINFO=$HOME/.local/tmux/share/terminfo"
Environment="TERMINFO_DIRS=$HOME/.local/tmux/share/terminfo:/usr/share/terminfo:/lib/terminfo"
Environment="LD_LIBRARY_PATH=$HOME/.local/tmux/lib"
Environment="CCDASH_WEB_HOST=$HOST"
Environment="CCDASH_WEB_PORT=$PORT"
Environment="CCDASH_WEB_PASSWORD=$escaped_pwd"
ExecStart=$PY_BIN -m ccdash.cli web --host $HOST --port $PORT
Restart=always
RestartSec=2
TimeoutStopSec=3

[Install]
WantedBy=default.target
EOF
  chmod 600 "$UNIT_FILE"

  systemctl --user daemon-reload
  systemctl --user enable "$UNIT_NAME" >/dev/null
  # 尝试启用 linger，使机器重启后无需登录 SSH 即可自动拉起服务
  if command -v loginctl >/dev/null 2>&1; then
    loginctl enable-linger "$USER" 2>/dev/null || true
  fi
  echo "[CCDash] 已配置开机自启服务 ($UNIT_FILE)"
}

remove_autostart() {
  if has_systemd_user; then
    systemctl --user disable --now "$UNIT_NAME" 2>/dev/null || true
    rm -f "$UNIT_FILE"
    systemctl --user daemon-reload 2>/dev/null || true
  else
    rm -f "$UNIT_FILE"
  fi
}

cleanup_legacy_procs() {
  if [ -f "$PID_FILE" ]; then
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 15); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.1
      done
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$PID_FILE"
  fi
  pkill -9 -f "ccdash\\.cli web.*--port $PORT" 2>/dev/null || true
}

wait_healthy() {
  for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.2
  done
  return 1
}

start_svc() {
  if has_systemd_user; then
    [ -f "$UNIT_FILE" ] || install_autostart
    if ! systemctl --user is-active --quiet "$UNIT_NAME"; then
      cleanup_legacy_procs
      systemctl --user start "$UNIT_NAME"
    fi
    if wait_healthy; then
      echo "[CCDash Web] 运行中 (systemd: $UNIT_NAME, http://$HOST:$PORT)"
      return 0
    fi
    echo "[CCDash Web] 启动超时，请查看日志: journalctl --user -u $UNIT_NAME -n 50" >&2
    return 1
  fi

  cleanup_legacy_procs
  TERMINFO="$HOME/.local/tmux/share/terminfo" TERMINFO_DIRS="$HOME/.local/tmux/share/terminfo:/usr/share/terminfo:/lib/terminfo" LD_LIBRARY_PATH="$HOME/.local/tmux/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" CCDASH_WEB_PASSWORD="$PASSWORD" setsid nohup "$PY_BIN" -m ccdash.cli web --host "$HOST" --port "$PORT" >>"$LOG_FILE" 2>&1 </dev/null &
  echo $! > "$PID_FILE"
  if wait_healthy; then
    local auth_note="无密码模式"
    [ -n "$PASSWORD" ] && auth_note="已启用密码保护"
    echo "[CCDash Web] 已启动 (PID $(cat "$PID_FILE"), http://$HOST:$PORT, $auth_note)"
    return 0
  fi
  echo "[CCDash Web] 启动超时，请检查日志: $LOG_FILE" >&2
  return 1
}

stop_svc() {
  if has_systemd_user && systemctl --user is-active --quiet "$UNIT_NAME"; then
    systemctl --user stop "$UNIT_NAME" || true
  fi
  cleanup_legacy_procs
  echo "[CCDash Web] 已停止"
}

restart_svc() {
  if has_systemd_user; then
    install_autostart
    # 先清理可能存在的非 systemd 手动进程，避免占用端口
    if ! systemctl --user is-active --quiet "$UNIT_NAME"; then
      cleanup_legacy_procs
    fi
    systemctl --user restart "$UNIT_NAME"
    if wait_healthy; then
      local auth_note="无密码模式"
      [ -n "$PASSWORD" ] && auth_note="已启用密码保护"
      echo "[CCDash Web] 已重启并开机自启 (systemd: $UNIT_NAME, http://$HOST:$PORT, $auth_note)"
      return 0
    fi
    echo "[CCDash Web] 重启超时，请查看日志: journalctl --user -u $UNIT_NAME -n 50" >&2
    return 1
  fi
  stop_svc
  start_svc
}

status_svc() {
  if has_systemd_user && [ -f "$UNIT_FILE" ]; then
    echo "[CCDash Web] 开机自启: $(systemctl --user is-enabled "$UNIT_NAME" 2>/dev/null || echo disabled)"
    echo "[CCDash Web] 服务状态: $(systemctl --user is-active "$UNIT_NAME" 2>/dev/null || echo inactive)"
  fi
  if curl -fsS "http://127.0.0.1:$PORT/api/health" 2>/dev/null; then
    echo
    return 0
  fi
  echo "[CCDash Web] 未响应 (http://127.0.0.1:$PORT)"
  return 1
}

case "$ACTION" in
  install-autostart) install_autostart ;;
  remove-autostart) remove_autostart ;;
  start) start_svc ;;
  stop) stop_svc ;;
  restart) restart_svc ;;
  status) status_svc ;;
  logs)
    if has_systemd_user; then
      journalctl --user -u "$UNIT_NAME" -n 50 --no-pager
    else
      tail -n 50 "$LOG_FILE" 2>/dev/null || true
    fi
    ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs|install-autostart|remove-autostart} [--host 0.0.0.0] [--port 18799] [--password 密码]" >&2
    exit 2
    ;;
esac
