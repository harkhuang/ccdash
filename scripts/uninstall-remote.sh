#!/usr/bin/env bash
set -euo pipefail

# 卸载：停止 Web 服务、移除 claude/codex/agy 共享 shim 与 shell 配置、移除 ccdash 命令。
# 不会终止任何正在运行的 claude/codex 会话（它们继续在 tmux 中运行，可用 tmux -L ccdash attach 接入）。

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "[CCDash Uninstall] 停止 Web 服务..."
"$ROOT_DIR/scripts/ccdash-service.sh" stop || true

echo "[CCDash Uninstall] 移除共享 shim 与 shell 配置..."
"$HOME/.local/bin/ccdash" setup --uninstall || true

rm -f "$HOME/.local/bin/ccdash"

if [ "${1:-}" = "--purge-data" ]; then
  rm -rf "$HOME/.local/share/ccdash"
  echo "[CCDash Uninstall] 已清理数据目录 ~/.local/share/ccdash"
fi
echo "[CCDash Uninstall] 完成。"
