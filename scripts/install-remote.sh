#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="$ROOT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"

echo "[CCDash] 安装目录: $ROOT_DIR"
mkdir -p "$BIN_DIR" "$HOME/.local/share/ccdash"

# 清理旧版本遗留别名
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

# 安装 claude 共享 shim：之后在任意终端直接运行 claude 即自动与 Web 页面和其他终端实时同步
"$BIN_DIR/ccdash" setup || echo "[CCDash] 提示：未找到 claude，稍后安装后再运行 ccdash setup"

# 3. 构建 Web 前端（React + TypeScript + xterm.js + Vite）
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

# 4. 启动/重启远端 Web 后台服务（默认监听 127.0.0.1:18799）
chmod +x "$ROOT_DIR/scripts/ccdash-service.sh" "$ROOT_DIR/scripts/uninstall-remote.sh"
"$ROOT_DIR/scripts/ccdash-service.sh" restart

echo "[CCDash] 安装完成。新开终端直接运行 claude 即可在终端与 Web 页面 1:1 实时同步。"
