"""Shell 透明托管钩子管理（bash / zsh 交互式 shell 函数）。

设计原则：
- 只拦截交互式终端里新敲的 `claude` / `codex`；非交互调用、管道、脚本、IDE 直接 spawn 一律透传。
- 不修改 PATH、不做 shim；注入块用起止标记隔离，幂等、可整段卸载。
- 发现已有同名 alias/function 时默认拒绝覆盖，必须显式 force。
- 已在用户自有 tmux（非 ccdash socket）或已在托管 pane 内时跳过托管，避免嵌套 tmux。
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

HOOK_BEGIN = "# >>> ccdash managed hook >>>"
HOOK_END = "# <<< ccdash managed hook <<<"

_CONFLICT_ALIAS_RE = re.compile(r"^\s*alias\s+(claude|codex)\s*=")
_CONFLICT_FUNC_RE = re.compile(r"^\s*(?:function\s+)?(claude|codex)\s*\(\s*\)")
_CONFLICT_FUNC_KW_RE = re.compile(r"^\s*function\s+(claude|codex)(?:\s|\{|$)")

_RC_BY_SHELL: dict[str, tuple[str, ...]] = {
    "bash": (".bashrc", ".bash_aliases"),
    "zsh": (".zshrc", ".zsh_aliases"),
}


@dataclass
class HookConflict:
    path: Path
    line_no: int
    line: str

    def to_dict(self) -> dict:
        return {"path": str(self.path), "line_no": self.line_no, "line": self.line.strip()}


@dataclass
class HookResult:
    ok: bool
    message: str
    installed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    conflicts: list[HookConflict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "message": self.message,
            "installed": self.installed,
            "removed": self.removed,
            "conflicts": [c.to_dict() for c in self.conflicts],
        }


def resolve_hook_ccdash_bin(ccdash_bin: Optional[str] = None, home: Optional[Path] = None) -> str:
    if ccdash_bin:
        return ccdash_bin
    found = shutil.which("ccdash")
    if found:
        return found
    base = home or Path.home()
    candidate = base / ".local" / "bin" / "ccdash"
    return str(candidate)


def build_hook_block(ccdash_bin: str, *, auto_shell: bool = False) -> str:
    qbin = shlex.quote(ccdash_bin)
    auto_shell_part = ""
    if auto_shell:
        auto_shell_part = """
# CCDASH_AUTO_SHELL=1：新开交互终端自动进入共享 tmux 会话池（可设 CCDASH_NO_AUTO_SHELL=1 临时跳过）
if [[ -t 0 && -t 1 && "$-" == *i* && -z "${CCDASH_MANAGED:-}" && -z "${CCDASH_NO_AUTO_SHELL:-}" && -z "${TMUX:-}" && -z "${VSCODE_RESOLVING_ENVIRONMENT:-}" && -z "${VSCODE_AGENT_FOLDER:-}" && -x "$__CCDASH_BIN" ]]; then
  "$__CCDASH_BIN" shell --transparent --cwd "$PWD"
fi"""
    return f"""{HOOK_BEGIN}
# Managed by CCDash. 卸载：ccdash hooks uninstall
__CCDASH_BIN={qbin}
__ccdash_launch() {{
  local _provider="$1"; shift
  local _ok=1
  # 仅交互式 TTY 且当前 shell 为交互式
  if [[ ! -t 0 || ! -t 1 ]]; then _ok=0; fi
  if [[ "$-" != *i* ]]; then _ok=0; fi
  if [[ -n "${{CCDASH_MANAGED:-}}" ]]; then _ok=0; fi
  # 已在 tmux 中：仅 ccdash 专用 socket 才允许继续（防嵌套 tmux）；用户自有 tmux 直跑原生
  if [[ -n "${{TMUX:-}}" ]]; then
    local _sock="${{TMUX%%,*}}"
    local _sockbase="${{_sock##*/}}"
    local _want="${{CCDASH_TMUX_SOCKET:-ccdash}}"
    if [[ "$_sockbase" != "$_want" && "$_sockbase" != "$_want"-* ]]; then _ok=0; fi
  fi
  # 参数扫描：非交互/查询类参数透传（provider 区分：Codex 的 -p 是 profile，不是 print）
  local _end=0 _a
  for _a in "$@"; do
    if [[ "$_end" == "1" ]]; then continue; fi
    case "$_a" in
      --) _end=1 ;;
      --version|-v|-h|--help) _ok=0 ;;
      -p|--print|--print=*|--input-format|--input-format=*|--output-format|--output-format=*)
        if [[ "$_provider" == "claude" ]]; then _ok=0; fi ;;
    esac
  done
  # 非交互子命令透传（避免把 CLI 管理命令拉进 tmux）
  if [[ $_ok == "1" && $# -gt 0 ]]; then
    if [[ "$_provider" == "claude" ]]; then
      case "$1" in mcp|config|doctor|update|install|setup-token) _ok=0 ;; esac
    else
      case "$1" in exec|login|logout|mcp|app-server|apply) _ok=0 ;; esac
    fi
  fi
  if [[ "$_ok" == "1" && -x "$__CCDASH_BIN" ]]; then
    "$__CCDASH_BIN" start "$_provider" --transparent --cwd "$PWD" -- "$@"
    return $?
  fi
  command "$_provider" "$@"
}}
claude() {{ __ccdash_launch claude "$@"; }}
codex() {{ __ccdash_launch codex "$@"; }}
ccs() {{ "$__CCDASH_BIN" shell "$@"; }}{auto_shell_part}
{HOOK_END}
"""


def _strip_managed_block(text: str) -> str:
    return re.sub(
        re.escape(HOOK_BEGIN) + r".*?" + re.escape(HOOK_END) + r"\n?",
        "",
        text,
        flags=re.S,
    )


def _has_managed_block(text: str) -> bool:
    return HOOK_BEGIN in text and HOOK_END in text


def _target_files(home: Path, shell: Optional[str] = None) -> list[tuple[str, Path]]:
    home = Path(home)
    if shell in ("bash", "zsh"):
        primary = home / _RC_BY_SHELL[shell][0]
        return [(shell, primary)]
    if shell:
        raise ValueError(f"不支持的 shell: {shell}（仅支持 bash 或 zsh）")

    out: list[tuple[str, Path]] = []
    user_shell = os.path.basename(os.environ.get("SHELL", "bash"))
    current = "zsh" if "zsh" in user_shell else ("bash" if "bash" in user_shell else "")
    for sh, names in _RC_BY_SHELL.items():
        rc = home / names[0]
        if rc.exists() or sh == current:
            out.append((sh, rc))
    if not out:
        sh = current or "bash"
        out.append((sh, home / _RC_BY_SHELL[sh][0]))
    return out


def find_conflicts(home: Path, shell: str, *, exclude_managed: bool = True) -> list[HookConflict]:
    home = Path(home)
    conflicts: list[HookConflict] = []
    for name in _RC_BY_SHELL.get(shell, ()):
        path = home / name
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        text = _strip_managed_block(raw) if exclude_managed else raw
        in_block = False
        for idx, line in enumerate(text.splitlines(), start=1):
            if HOOK_BEGIN in line:
                in_block = True
                continue
            if HOOK_END in line:
                in_block = False
                continue
            if in_block:
                continue
            if _CONFLICT_ALIAS_RE.match(line) or _CONFLICT_FUNC_RE.match(line) or _CONFLICT_FUNC_KW_RE.match(line):
                conflicts.append(HookConflict(path=path, line_no=idx, line=line))
    return conflicts


def install_hooks(
    home: Path,
    *,
    ccdash_bin: Optional[str] = None,
    shell: Optional[str] = None,
    force: bool = False,
    auto_shell: bool = False,
) -> HookResult:
    home = Path(home)
    if shell not in (None, "bash", "zsh"):
        raise ValueError(f"不支持的 shell: {shell}（仅支持 bash 或 zsh）")
    targets = _target_files(home, shell)
    conflicts: list[HookConflict] = []
    for sh, _ in targets:
        conflicts.extend(find_conflicts(home, sh))
    if conflicts and not force:
        details = "; ".join(f"{c.path}:{c.line_no} {c.line.strip()}" for c in conflicts[:5])
        return HookResult(
            ok=False,
            message=f"检测到已有 claude/codex 别名或函数定义，拒绝覆盖（使用 --force-hook 强制写入）：{details}",
            conflicts=conflicts,
        )

    block = build_hook_block(resolve_hook_ccdash_bin(ccdash_bin, home), auto_shell=auto_shell)
    installed: list[str] = []
    for _, rc in targets:
        existing = rc.read_text(encoding="utf-8", errors="replace") if rc.is_file() else ""
        stripped = _strip_managed_block(existing).rstrip("\n")
        new_text = (stripped + "\n\n" if stripped else "") + block
        if not new_text.endswith("\n"):
            new_text += "\n"
        if rc.is_file() and rc.read_text(encoding="utf-8", errors="replace") == new_text:
            installed.append(str(rc))
            continue
        rc.parent.mkdir(parents=True, exist_ok=True)
        rc.write_text(new_text, encoding="utf-8")
        installed.append(str(rc))
    return HookResult(ok=True, message=f"已注入透明托管钩子：{', '.join(installed)}", installed=installed)


def uninstall_hooks(home: Path, *, shell: Optional[str] = None) -> HookResult:
    home = Path(home)
    targets = _target_files(home, shell) if shell is not None else [
        (sh, home / names[0]) for sh, names in _RC_BY_SHELL.items()
    ]
    removed: list[str] = []
    for _, rc in targets:
        if not rc.is_file():
            continue
        existing = rc.read_text(encoding="utf-8", errors="replace")
        if not _has_managed_block(existing):
            continue
        stripped = _strip_managed_block(existing).rstrip("\n")
        rc.write_text((stripped + "\n") if stripped else "", encoding="utf-8")
        removed.append(str(rc))
    if removed:
        return HookResult(ok=True, message=f"已移除透明托管钩子：{', '.join(removed)}", removed=removed)
    return HookResult(ok=True, message="未发现已注入的 ccdash 托管钩子", removed=[])


def hook_status(home: Path) -> dict:
    home = Path(home)
    files: list[dict] = []
    any_installed = False
    for sh, names in _RC_BY_SHELL.items():
        rc = home / names[0]
        exists = rc.is_file()
        installed = False
        if exists:
            try:
                content = rc.read_text(encoding="utf-8", errors="replace")
                installed = _has_managed_block(content)
            except Exception:
                installed = False
        any_installed = any_installed or installed
        auto_shell_on = False
        if exists and installed:
            try:
                auto_shell_on = "CCDASH_AUTO_SHELL=1" in rc.read_text(encoding="utf-8", errors="replace")
            except Exception:
                auto_shell_on = False
        conflicts = find_conflicts(home, sh) if exists else []
        files.append(
            {
                "shell": sh,
                "rc_file": str(rc),
                "exists": exists,
                "installed": installed,
                "auto_shell": auto_shell_on,
                "conflicts": [c.to_dict() for c in conflicts],
            }
        )
    return {"installed": any_installed, "auto_shell": any(f.get("auto_shell") for f in files), "files": files}
