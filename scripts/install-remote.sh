#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="$ROOT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"

echo "[CCDash] 安装目录: $ROOT_DIR"
mkdir -p "$BIN_DIR" "$HOME/.local/share/ccdash"

# 清理历史遗留别名
rm -f "$BIN_DIR/ccstart" "$BIN_DIR/cxstart" "$BIN_DIR/agystart"

# 1. Python 虚拟环境与依赖安装
if [ ! -d "$VENV_DIR" ]; then
  if command -v uv >/dev/null 2>&1; then
    uv venv "$VENV_DIR" --python 3.12
  else
    python3 -m venv "$VENV_DIR"
  fi
fi

if command -v uv >/dev/null 2>&1; then
  uv pip install --python "$VENV_DIR/bin/python" -e "$ROOT_DIR[dev]"
else
  "$VENV_DIR/bin/pip" install --upgrade pip
  "$VENV_DIR/bin/pip" install -e "$ROOT_DIR[dev]"
fi

# 2. 安装命令行入口（绝不覆盖 /bin/dash）
cat > "$BIN_DIR/ccdash" <<EOF
#!/usr/bin/env bash
exec "$VENV_DIR/bin/python" -m ccdash.cli "\$@"
EOF
chmod +x "$BIN_DIR/ccdash"

# 3. 安装 claude 共享 shim：之后在任意终端直接运行 claude 即自动与 Web 页面和其他终端实时同步
"$BIN_DIR/ccdash" setup || echo "[CCDash] 提示：未在 PATH 找到 claude，稍后安装后再运行 ccdash setup"

# 4. 构建 Web 前端
if [ -d "$ROOT_DIR/web" ] && command -v npm >/dev/null 2>&1; then
  echo "[CCDash] 构建 Web 前端..."
  (
    cd "$ROOT_DIR/web"
    if [ ! -d node_modules ]; then
      npm install --no-audit --no-fund
    fi
    npm run build
  )
fi

# 5. 安装 systemd --user 开机自启服务并立即启动（默认监听 0.0.0.0:18799）
chmod +x "$ROOT_DIR/scripts/ccdash-service.sh" "$ROOT_DIR/scripts/uninstall-remote.sh"
"$ROOT_DIR/scripts/ccdash-service.sh" restart

echo "[CCDash] 安装完成且已开启开机自启！"
echo "[CCDash] 新开终端直接运行 claude，浏览器打开 http://<主机IP>:18799 即可使用。"
