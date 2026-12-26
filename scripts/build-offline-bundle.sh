#!/usr/bin/env bash
set -euo pipefail

# 构建面向内网 Ubuntu 20.04 (glibc 2.31, x86_64) 的全离线自包含运行包
# 用法: bash scripts/build-offline-bundle.sh

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -nE 's/^version = "([^"]+)"/\1/p' "$ROOT_DIR/pyproject.toml" | head -n1)"
VERSION="${VERSION:-2.0.0}"
BUNDLE_NAME="ccdash-v${VERSION}-ubuntu20-x86_64"
OUT_DIR="$ROOT_DIR/dist"
STAGE_DIR="$OUT_DIR/$BUNDLE_NAME"
ARCHIVE="$OUT_DIR/${BUNDLE_NAME}.tar.gz"

echo "[Build] 目标产物: $ARCHIVE"
rm -rf "$STAGE_DIR" "$ARCHIVE" "${ARCHIVE}.sha256"
mkdir -p "$STAGE_DIR/runtime" "$STAGE_DIR/web" "$STAGE_DIR/scripts" "$STAGE_DIR/bin" "$STAGE_DIR/tarpackage"

# 1. 确保前端 web/dist 已构建
if [ ! -f "$ROOT_DIR/web/dist/index.html" ]; then
  echo "[Build] 构建 Web 前端..."
  (cd "$ROOT_DIR/web" && npm run build)
fi
cp -a "$ROOT_DIR/web/dist" "$STAGE_DIR/web/dist"

# 2. 使用 uv 获取独立的 python-build-standalone CPython 3.12（兼容 Ubuntu 20.04 / glibc 2.31）
echo "[Build] 准备独立便携 Python 3.12 运行时 (manylinux / glibc <= 2.31)..."
uv python install 3.12 --python-preference only-managed
MANAGED_PY="$(uv python find 3.12 --python-preference only-managed)"
PY_ROOT="$(cd "$(dirname "$MANAGED_PY")/.." && pwd)"
echo "[Build] 独立 Python 目录: $PY_ROOT"
cp -aL "$PY_ROOT" "$STAGE_DIR/runtime/python"

BUNDLE_PY="$STAGE_DIR/runtime/python/bin/python3"

# 3. 预装 ccdash 及全部运行依赖到便携 Python 的 site-packages（非 editable，完全自包含）
echo "[Build] 安装 ccdash 与全部运行依赖到便携运行时..."
rm -f "$STAGE_DIR/runtime/python/lib/python3.12/EXTERNALLY-MANAGED"
uv pip install --python "$BUNDLE_PY" --break-system-packages "$ROOT_DIR" websockets

# 清理 __pycache__ 与测试冗余以减小包体积
find "$STAGE_DIR/runtime/python" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
find "$STAGE_DIR/runtime/python" -type f -name "*.pyc" -delete 2>/dev/null || true

# 4. 复制离线 tmux 3.8a (glibc 2.31)
if [ -f "$ROOT_DIR/tarpackage/tmux-3.8a-offline-glibc231-x86_64.tar.gz" ]; then
  cp -a "$ROOT_DIR/tarpackage/tmux-3.8a-offline-glibc231-x86_64.tar.gz" "$STAGE_DIR/tarpackage/"
fi

# 5. 复制服务管理与卸载脚本
cp -a "$ROOT_DIR/scripts/ccdash-service.sh" "$STAGE_DIR/scripts/"
cp -a "$ROOT_DIR/scripts/uninstall-remote.sh" "$STAGE_DIR/scripts/"
chmod +x "$STAGE_DIR/scripts/ccdash-service.sh" "$STAGE_DIR/scripts/uninstall-remote.sh"

# 6. 生成便携入口 bin/ccdash
cat > "$STAGE_DIR/bin/ccdash" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
ROOT_DIR="$(cd -P "$(dirname "$SOURCE")/.." && pwd)"
export CCDASH_WEB_DIST="$ROOT_DIR/web/dist"
if [ -d "$HOME/.local/tmux/share/terminfo" ]; then
  export TERMINFO="$HOME/.local/tmux/share/terminfo"
  export TERMINFO_DIRS="$HOME/.local/tmux/share/terminfo:/usr/share/terminfo:/lib/terminfo"
  export LD_LIBRARY_PATH="$HOME/.local/tmux/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
exec "$ROOT_DIR/runtime/python/bin/python3" -m ccdash.cli "$@"
EOF
chmod +x "$STAGE_DIR/bin/ccdash"

# 7. 生成内网一键离线安装与启动脚本 install-offline.sh
cat > "$STAGE_DIR/install-offline.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
export PATH="$BIN_DIR:$PATH"

HOST="${CCDASH_WEB_HOST:-0.0.0.0}"
PORT="${CCDASH_WEB_PORT:-18799}"
PASSWORD="${CCDASH_WEB_PASSWORD:-}"

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --port|-p) PORT="$2"; shift 2 ;;
    --password|--pwd) PASSWORD="$2"; shift 2 ;;
    *)
      echo "用法: $0 [--host 0.0.0.0] [--port 18799] [--password 访问密码]" >&2
      exit 2
      ;;
  esac
done

mkdir -p "$BIN_DIR" "$HOME/.local/share/ccdash"
echo "[CCDash Offline] 安装目录: $ROOT_DIR"

# 1. 如本机无 tmux 或版本低于 3.2，自动安装内置离线 tmux 3.8a (glibc 2.31)
need_tmux=1
if command -v tmux >/dev/null 2>&1; then
  ver="$(tmux -V 2>/dev/null | sed -nE 's/^tmux ([0-9]+\.[0-9]+).*/\1/p' || true)"
  if [ -n "$ver" ] && awk -v v="$ver" 'BEGIN { exit !(v+0 >= 3.2) }'; then
    need_tmux=0
  fi
fi

TMUX_TAR="$ROOT_DIR/tarpackage/tmux-3.8a-offline-glibc231-x86_64.tar.gz"
if [ "$need_tmux" -eq 1 ] && [ -f "$TMUX_TAR" ]; then
  echo "[CCDash Offline] 检测到系统 tmux 缺失或版本较低，正在离线安装内置 tmux 3.8a..."
  TMP_TMUX="$(mktemp -d)"
  tar -xzf "$TMUX_TAR" -C "$TMP_TMUX"
  TMUX_INSTALLER="$(find "$TMP_TMUX" -maxdepth 2 -type f -name install.sh | head -n1 || true)"
  if [ -n "$TMUX_INSTALLER" ]; then
    bash "$TMUX_INSTALLER" --prefix "$HOME/.local/tmux" --force
    if [ -x "$HOME/.local/tmux/bin/tmux" ]; then
      ln -sf "$HOME/.local/tmux/bin/tmux" "$BIN_DIR/tmux"
    fi
  else
    TMUX_BIN="$(find "$TMP_TMUX" -type f -name tmux -perm -u+x | head -n1 || true)"
    if [ -n "$TMUX_BIN" ]; then
      cp -f "$TMUX_BIN" "$BIN_DIR/tmux"
      chmod +x "$BIN_DIR/tmux"
    fi
  fi
  rm -rf "$TMP_TMUX"
  hash -r 2>/dev/null || true
  echo "[CCDash Offline] 当前 tmux 版本: $(tmux -V 2>/dev/null || echo unknown)"
fi

# 2. 安装 ccdash 入口命令
ln -sf "$ROOT_DIR/bin/ccdash" "$BIN_DIR/ccdash"

# 3. 安装 claude 无感共享 shim
"$BIN_DIR/ccdash" setup || echo "[CCDash Offline] 提示：未在 PATH 找到 claude，安装 claude 后运行 ccdash setup 即可"

# 4. 启动 Web 服务并注册开机自启
CCDASH_WEB_HOST="$HOST" CCDASH_WEB_PORT="$PORT" CCDASH_WEB_PASSWORD="$PASSWORD" \
  "$ROOT_DIR/scripts/ccdash-service.sh" restart

echo "[CCDash Offline] 离线安装完成！"
if [ -n "$PASSWORD" ]; then
  echo "[CCDash Offline] 浏览器访问: http://<服务器IP>:$PORT（已启用密码保护）"
else
  echo "[CCDash Offline] 浏览器访问: http://<服务器IP>:$PORT（无密码模式；如需密码请传 --password）"
fi
echo "[CCDash Offline] 新开终端直接运行 claude 即可自动同步。"
EOF
chmod +x "$STAGE_DIR/install-offline.sh"

# 8. 生成简明离线部署说明
cat > "$STAGE_DIR/README-OFFLINE.md" <<EOF
# CCDash v${VERSION} — Ubuntu 20.04+ 全离线免依赖运行包

本包内置独立便携 Python 3.12（兼容 Ubuntu 20.04 / glibc 2.31）、全部 Python 依赖、已构建好的 Web 前端以及离线 tmux 3.8a，**无需任何外网连接、无需安装系统 Python 或 Node.js**。

## 快速部署（内网 Ubuntu 20.04）

\`\`\`bash
# 1. 解压
tar -xzf ${BUNDLE_NAME}.tar.gz
cd ${BUNDLE_NAME}

# 2. 一键离线安装并开启开机自启（推荐指定端口与密码）
bash install-offline.sh --port 18799 --password 你的访问密码

# 或无密码模式启动
bash install-offline.sh
\`\`\`

## 仅临时前台运行（不安装服务）

\`\`\`bash
./bin/ccdash web --host 0.0.0.0 --port 18799 --password 你的访问密码
\`\`\`
EOF

# 9. 校验便携运行时中所有原生 .so 的最高 GLIBC 符号版本（必须 <= 2.31）
echo "[Build] 校验全部二进制与 .so 的 GLIBC 版本上限 (Ubuntu 20.04 = 2.31)..."
BAD_GLIBC="$(
  find "$STAGE_DIR/runtime/python" -type f \( -name "*.so*" -o -name "python3*" \) -print0 |
  xargs -0 -r objdump -T 2>/dev/null |
  grep -oE 'GLIBC_[0-9]+\.[0-9]+' |
  sort -uV |
  awk -F_ '{ split($2, v, "."); if (v[1]*1000 + v[2] > 2031) print $0 }' || true
)"
if [ -n "$BAD_GLIBC" ]; then
  echo "[Build] 警告：检测到高于 GLIBC_2.31 的符号：$BAD_GLIBC" >&2
  exit 1
fi
echo "[Build] GLIBC 兼容性校验通过（全部 <= GLIBC_2.31，完美兼容 Ubuntu 20.04）！"

# 10. 打包 tar.gz 与 sha256
echo "[Build] 正在压缩打包 $ARCHIVE ..."
tar -czf "$ARCHIVE" -C "$OUT_DIR" "$BUNDLE_NAME"
(cd "$OUT_DIR" && sha256sum "$(basename "$ARCHIVE")" > "${ARCHIVE}.sha256")
rm -rf "$STAGE_DIR"

ls -lh "$ARCHIVE" "${ARCHIVE}.sha256"
echo "[Build] 完成！"
