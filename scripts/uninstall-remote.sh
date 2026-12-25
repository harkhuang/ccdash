#!/usr/bin/env bash
set -euo pipefail

# 安全卸载脚本：仅停止 CCDash Web 服务、关闭共享 DASH 看板、移除 ~/.local/bin/ccdash* 快捷命令。
# 严格保护：绝不终止任何正在运行的 Claude Code 或 Codex CLI 进程，默认保留已读数据库以便回滚。

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOCKET="${CCDASH_TMUX_SOCKET:-ccdash}"
DESK="${CCDASH_DESK_SESSION:-ccdash-desk}"

echo "[CCDash Uninstall] 停止 Web 服务..."
if [ -x "$ROOT_DIR/scripts/ccdash-service.sh" ]; then
  "$ROOT_DIR/scripts/ccdash-service.sh" stop || true
fi

echo "[CCDash Uninstall] 仅关闭共享 DASH 会话（保留所有运行中的工程 Claude/Codex 会话）..."
if tmux -L "$SOCKET" has-session -t "=$DESK" 2>/dev/null; then
  tmux -L "$SOCKET" kill-session -t "=$DESK" || true
fi

echo "[CCDash Uninstall] 移除 shell 透明托管钩子..."
if [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  "$ROOT_DIR/.venv/bin/python" -m ccdash.cli hooks uninstall || true
else
  for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
    [ -f "$rc" ] || continue
    if grep -q '^# >>> ccdash managed hook >>>$' "$rc"; then
      sed -i '/^# >>> ccdash managed hook >>>$/,/^# <<< ccdash managed hook <<<$/d' "$rc" || true
    fi
  done
fi

echo "[CCDash Uninstall] 移除用户级快捷命令..."
rm -f "$HOME/.local/bin/ccdash" "$HOME/.local/bin/ccstart" "$HOME/.local/bin/cxstart" "$HOME/.local/bin/agystart"

if [ "${1:-}" = "--purge-data" ]; then
  echo "[CCDash Uninstall] 清理本地数据目录 ~/.local/share/ccdash..."
  rm -rf "$HOME/.local/share/ccdash"
else
  echo "[CCDash Uninstall] 已保留持久化数据目录 ~/.local/share/ccdash（如需一并清理请追加 --purge-data）。"
fi

echo "[CCDash Uninstall] 完成。正在运行的 Claude / Codex 进程未受影响。"
