#!/usr/bin/env bash
set -euo pipefail

# 卸载：停止并移除开机自启 Web 服务、移除 claude 共享 shim 与 shell 配置、移除 ccdash 命令。
# 不会终止任何正在运行的 claude 会话（它们继续在 tmux 中运行）。

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "[CCDash Uninstall] 停止并移除开机自启 Web 服务..."
"$ROOT_DIR/scripts/ccdash-service.sh" remove-autostart || true
"$ROOT_DIR/scripts/ccdash-service.sh" stop || true

echo "[CCDash Uninstall] 移除共享 shim 与 shell 配置..."
if [ -x "$HOME/.local/bin/ccdash" ]; then
  "$HOME/.local/bin/ccdash" setup --uninstall || true
fi

rm -f "$HOME/.local/bin/ccdash" "$HOME/.local/bin/ccstart" "$HOME/.local/bin/cxstart" "$HOME/.local/bin/agystart"

if [ "${1:-}" = "--purge-data" ]; then
  rm -rf "$HOME/.local/share/ccdash"
  echo "[CCDash Uninstall] 已清理数据目录 ~/.local/share/ccdash"
fi
echo "[CCDash Uninstall] 完成。"
