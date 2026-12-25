#!/usr/bin/env bash
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV_DIR="$ROOT_DIR/.venv"
BIN_DIR="$HOME/.local/bin"
TMUX_MIN_MAJOR=3
TMUX_MIN_MINOR=2
FORCE_HOOK=0
BOOTSTRAP_TMUX_MODE="auto"

for arg in "$@"; do
  case "$arg" in
    --force-hook) FORCE_HOOK=1 ;;
    --bootstrap-tmux) BOOTSTRAP_TMUX_MODE="yes" ;;
    --no-bootstrap-tmux) BOOTSTRAP_TMUX_MODE="no" ;;
  esac
done

tmux_bin_ok() {
  local bin="$1"
  [ -n "$bin" ] && [ -x "$bin" ] || return 1
  local out maj min
  out="$("$bin" -V 2>/dev/null || true)"
  maj="$(printf '%s' "$out" | sed -nE 's/^tmux (next-)?([0-9]+)\.([0-9]+).*/\2/p' | head -n1)"
  min="$(printf '%s' "$out" | sed -nE 's/^tmux (next-)?([0-9]+)\.([0-9]+).*/\3/p' | head -n1)"
  [ -n "$maj" ] && [ -n "$min" ] || return 1
  [ "$maj" -gt "$TMUX_MIN_MAJOR" ] || { [ "$maj" -eq "$TMUX_MIN_MAJOR" ] && [ "$min" -ge "$TMUX_MIN_MINOR" ]; }
}

resolve_tmux_bin() {
  local data_dir="${CCDASH_DATA_DIR:-$HOME/.local/share/ccdash}"
  if [ -n "${CCDASH_TMUX_BIN:-}" ] && [ -x "$CCDASH_TMUX_BIN" ]; then
    printf '%s\n' "$CCDASH_TMUX_BIN"
    return 0
  fi
  if [ -x "$data_dir/tools/tmux/bin/tmux" ]; then
    printf '%s\n' "$data_dir/tools/tmux/bin/tmux"
    return 0
  fi
  command -v tmux 2>/dev/null || true
}

bootstrap_user_tmux() {
  local data_dir="${CCDASH_DATA_DIR:-$HOME/.local/share/ccdash}"
  local tools="$data_dir/tools"
  local mm_dir="$tools/micromamba-bin"
  local mm="$mm_dir/micromamba"
  local arch url sha mm_ver="2.10.0-1"
  case "$(uname -m)" in
    x86_64|amd64) arch="linux-64"; sha="73ffc9f5294c552c6abf3c647a014e3076a19e6dccd01286302e923a1cba9d1d" ;;
    aarch64|arm64) arch="linux-aarch64"; sha="5f052d6b83c48b49cadd4a1819600835e8d9d33052879a9b68c9880de90e4b07" ;;
    *) echo "[CCDash] 不支持的架构 $(uname -m)，无法自动安装用户级 tmux" >&2; return 1 ;;
  esac
  url="${CCDASH_MICROMAMBA_URL:-https://github.com/mamba-org/micromamba-releases/releases/download/${mm_ver}/micromamba-${arch}}"
  sha="${CCDASH_MICROMAMBA_SHA256:-$sha}"
  mkdir -p "$mm_dir" "$tools"
  if [ ! -x "$mm" ]; then
    echo "[CCDash] 下载 micromamba ${mm_ver} (${arch}) 到用户目录..."
    curl -fL --retry 3 -o "$mm.download" "$url"
    printf '%s  %s\n' "$sha" "$mm.download" | sha256sum -c -
    mv "$mm.download" "$mm"
    chmod +x "$mm"
  fi
  echo "[CCDash] 使用 conda-forge 在用户目录安装 tmux=3.4 ..."
  MAMBA_ROOT_PREFIX="$tools/mamba" "$mm" create -y -q -p "$tools/tmux" -c conda-forge "tmux=3.4"
  "$tools/tmux/bin/tmux" -V
}

ensure_tmux() {
  local bin
  bin="$(resolve_tmux_bin)"
  if tmux_bin_ok "$bin"; then
    echo "[CCDash] tmux 检查通过: $bin ($("$bin" -V))"
    return 0
  fi
  echo "[CCDash] 未找到 tmux >= ${TMUX_MIN_MAJOR}.${TMUX_MIN_MINOR}（当前: ${bin:-未安装}）" >&2
  if [ "$BOOTSTRAP_TMUX_MODE" = "no" ]; then
    echo "[CCDash] 已指定 --no-bootstrap-tmux；请手动安装 tmux >= 3.2 或设置 CCDASH_TMUX_BIN。" >&2
    return 1
  fi
  if [ "$BOOTSTRAP_TMUX_MODE" = "auto" ]; then
    if [ -t 0 ]; then
      local ans="y"
      read -r -p "[CCDash] 是否自动在用户目录安装 tmux >= 3.2（无需 root，使用 micromamba + conda-forge）? [Y/n] " ans || true
      case "${ans:-y}" in n|N|no|NO) BOOTSTRAP_TMUX_MODE="no" ;; esac
    else
      echo "[CCDash] 非交互环境且未指定 --bootstrap-tmux，跳过自动安装。" >&2
      echo "[CCDash] 手动命令：bash scripts/install-remote.sh --bootstrap-tmux" >&2
      return 1
    fi
  fi
  if [ "$BOOTSTRAP_TMUX_MODE" = "no" ]; then
    echo "[CCDash] 已跳过自动安装 tmux；请手动安装 tmux >= 3.2 或设置 CCDASH_TMUX_BIN。" >&2
    return 1
  fi
  bootstrap_user_tmux
  local newbin
  newbin="$(resolve_tmux_bin)"
  tmux_bin_ok "$newbin" || { echo "[CCDash] 用户级 tmux 安装后仍未通过版本检查: $newbin" >&2; return 1; }
  echo "[CCDash] 用户级 tmux 就绪: $newbin ($("$newbin" -V))"
}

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

# 清理旧版便捷包装（透明托管钩子生效后不再需要 ccstart/cxstart/agystart）
rm -f "$BIN_DIR/ccstart" "$BIN_DIR/cxstart" "$BIN_DIR/agystart"

# 2.5 检查/引导安装用户级 tmux >= 3.2（环境变量透传 `new-session -e` 所需）
ensure_tmux

# 2.6 注入 shell 透明托管钩子（bash/zsh 交互式 shell）
HOOK_ARGS=(hooks install --bin "$BIN_DIR/ccdash")
if [ "$FORCE_HOOK" = "1" ]; then
  HOOK_ARGS+=(--force-hook)
fi
if "$VENV_DIR/bin/python" -m ccdash.cli "${HOOK_ARGS[@]}"; then
  echo "[CCDash] 透明托管钩子已就绪（新开终端或 source rc 后生效）。"
else
  echo "[CCDash] 警告：透明托管钩子未写入（存在冲突或失败，详见上方提示）；可手动运行 ccdash hooks install。" >&2
fi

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
