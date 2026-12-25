#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="$ROOT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"

echo "[CCDash] 安装目录: $ROOT_DIR"
mkdir -p "$BIN_DIR" "$HOME/.local/share/ccdash"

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

# 便捷启动别名：ccstart / cxstart / agystart
cat > "$BIN_DIR/ccstart" <<EOF
#!/usr/bin/env bash
exec "$BIN_DIR/ccdash" start claude "\$@"
EOF
chmod +x "$BIN_DIR/ccstart"

cat > "$BIN_DIR/cxstart" <<EOF
#!/usr/bin/env bash
exec "$BIN_DIR/ccdash" start codex "\$@"
EOF
chmod +x "$BIN_DIR/cxstart"

cat > "$BIN_DIR/agystart" <<EOF
#!/usr/bin/env bash
exec "$BIN_DIR/ccdash" start agy "\$@"
EOF
chmod +x "$BIN_DIR/agystart"

# 3. 构建 Web 前端（React + TypeScript + Vite）
if [ -d "$ROOT_DIR/web" ] && command -v npm >/dev/null 2>&1; then
  echo "[CCDash] 构建 Web Dashboard..."
  (
    cd "$ROOT_DIR/web"
    if [ ! -d node_modules ]; then
      npm install --no-audit --no-fund
    fi
    npm run build
  )
fi

# 4. 启动/重启远端 Web 后台服务（仅监听 127.0.0.1:18787）
chmod +x "$ROOT_DIR/scripts/ccdash-service.sh" "$ROOT_DIR/scripts/uninstall-remote.sh"
"$ROOT_DIR/scripts/ccdash-service.sh" restart

echo "[CCDash] 安装完成。运行 ccdash doctor 检查状态。"
