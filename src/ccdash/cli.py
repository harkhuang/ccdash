"""CCDash 命令行主入口。

用法：
  ccdash                    # 启动或连接共享 tmux DASH 工作台（等同 ccdash desk）
  ccdash desk               # 启动或连接共享 tmux DASH 工作台
  ccdash tui [--once]       # 在当前终端直接运行 TUI（--once 输出单帧用于检查）
  ccdash start claude [...] # 在专用 tmux 中启动可共享的原生 Claude Code
  ccdash start codex [...]  # 在专用 tmux 中启动可共享的原生 Codex CLI
  ccdash start agy [...]    # 在专用 tmux 中启动可共享的原生 Antigravity CLI（默认不自动跳过权限确认）
  ccdash web [--port 18787] # 启动 Web Dashboard 后端（默认仅监听 127.0.0.1）
  ccdash doctor [--json]    # 运行环境、进程发现与 tmux 自检
  ccdash list [--json]      # 列出所有发现的 Claude / Codex / Agy 会话
  ccdash jump <provider> <sid> --client <tty>  # 执行精准定向跳转
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional

from . import __version__
from .config import CCDashConfig
from .core.service import CCDashService
from .tmux_ctrl.jump import execute_jump
from .tmux_ctrl.launcher import start_managed_session
from .tmux_ctrl.server import TmuxController, TmuxError


def _cmd_desk(config: CCDashConfig) -> int:
    ctrl = TmuxController(config)
    try:
        return ctrl.attach_or_switch_desk()
    except TmuxError as exc:
        print(f"CCDash 启动失败: {exc}", file=sys.stderr)
        return 1


def _cmd_tui(config: CCDashConfig, once: bool, width: int, height: int) -> int:
    from .tui.app import CCDashTUI

    svc = CCDashService(config)
    app = CCDashTUI(svc)
    if once:
        app.refresh_data(full_history=True)
        print(app.render_once(width=width, height=height))
        return 0
    return app.run()


def _cmd_start(config: CCDashConfig, provider: str, extra: list[str], detach: bool, cwd: Optional[str]) -> int:
    try:
        sess, pane = start_managed_session(config, provider, extra, cwd=cwd, detach=detach)
        if detach:
            print(json.dumps({"ok": True, "provider": provider, "session": sess, "pane": pane}, ensure_ascii=False))
        return 0
    except (TmuxError, ValueError) as exc:
        print(f"启动受管 {provider} 失败: {exc}", file=sys.stderr)
        return 1


def _cmd_doctor(config: CCDashConfig, as_json: bool) -> int:
    svc = CCDashService(config)
    rep = svc.doctor()
    if as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0

    d = rep["discovery"]
    tm = rep["tmux"]
    print(f"CCDash Doctor v{__version__} ({rep['checked_at']})")
    print(f"  数据目录: {rep['config']['data_dir']}")
    print(f"  OS 进程 : Claude={d['os_claude_procs']}  Codex交互={d['os_codex_interactive_procs']}  Codex守护(忽略)={d['os_codex_daemon_procs_ignored']}  Agy={d.get('os_agy_procs', 0)}")
    print(f"  发现会话: 总计={d['total_discovered_sessions']} (Claude={d['claude_sessions']}, Codex={d['codex_sessions']}, Agy={d.get('agy_sessions', 0)})  在线={d['online_sessions']}  可跳={d['jumpable_sessions']}  待关联={d['unlinked_processes']}")
    print(f"  tmux({tm['socket']}): running={tm['server_running']} desk={tm['desk_exists']} panes={tm['pane_count']} clients={tm['client_count']}")
    if rep["online_details"]:
        print("\n在线实例核验:")
        for item in rep["online_details"]:
            flag = "[进入]" if item["can_jump"] else "[只读]"
            print(f"  {flag} {item['provider']:6} PID={item['pid']} TTY={item['tty'] or '-':12} 状态={item['status']:8} {item['jump_reason']}")
    if rep["issues"]:
        print("\n诊断提示:")
        for iss in rep["issues"]:
            print(f"  - [{iss['severity']}] {iss['scope']}: {iss['message']}")
    return 0


def _cmd_list(config: CCDashConfig, as_json: bool, online_only: bool) -> int:
    svc = CCDashService(config)
    sessions = svc.refresh(full_history=not online_only)
    if online_only:
        sessions = [s for s in sessions if s.is_online]
    if as_json:
        print(json.dumps([s.to_dict() for s in sessions], ensure_ascii=False, indent=2))
        return 0
    for s in sessions[:40]:
        flag = "[进入]" if s.can_jump else "[只读]"
        unread = "未读" if s.is_unread else "已读"
        print(f"{s.status.value:7} {unread} {s.provider:6} {flag} {s.project_name:18} {s.session_id[:12]}  {s.latest_summary[:56]}")
    return 0


def _cmd_web(config: CCDashConfig, host: str, port: int) -> int:
    import uvicorn
    from .web.api import create_app

    app = create_app(config)
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


def _cmd_jump(config: CCDashConfig, provider: str, session_id: str, client_tty: str) -> int:
    svc = CCDashService(config)
    res = execute_jump(svc, provider=provider, session_id=session_id, source_client=client_tty, action="cli_jump", page="cli")
    print(json.dumps(res.to_dict(), ensure_ascii=False))
    return 0 if res.ok else 1


def _cmd_tmux_return(config: CCDashConfig, client_tty: str) -> int:
    ctrl = TmuxController(config)
    ok, msg = ctrl.return_client_to_desk(client_tty)
    if not ok:
        print(msg, file=sys.stderr)
    return 0 if ok else 1


def main(argv: Optional[list[str]] = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    config = CCDashConfig.from_env()

    # 无参数默认进入共享看板 desk
    if not args_in:
        return _cmd_desk(config)

    # 特殊处理 `ccdash start claude|codex|agy [任意透传参数]`，避免 argparse 吞掉原生 CLI 参数
    if args_in[0] == "start":
        if len(args_in) < 2 or args_in[1] not in ("claude", "codex", "agy"):
            print("用法: ccdash start <claude|codex|agy> [--detach] [--cwd DIR] [-- 原生参数...]", file=sys.stderr)
            return 2
        provider = args_in[1]
        rest = args_in[2:]
        detach = False
        cwd = None
        extra: list[str] = []
        i = 0
        while i < len(rest):
            tok = rest[i]
            if tok == "--":
                extra.extend(rest[i + 1 :])
                break
            if tok == "--detach":
                detach = True
                i += 1
            elif tok == "--cwd" and i + 1 < len(rest):
                cwd = rest[i + 1]
                i += 2
            else:
                extra.append(tok)
                i += 1
        return _cmd_start(config, provider, extra, detach=detach, cwd=cwd)

    parser = argparse.ArgumentParser(prog="ccdash", description="CCDash 个人 AI 多 Agent 总控工作台")
    parser.add_argument("--version", action="version", version=f"ccdash {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("desk", help="进入或创建共享 tmux DASH 工作台")

    p_tui = sub.add_parser("tui", help="在当前终端运行 TUI")
    p_tui.add_argument("--once", action="store_true", help="渲染一帧后退出")
    p_tui.add_argument("--width", type=int, default=120)
    p_tui.add_argument("--height", type=int, default=36)

    p_web = sub.add_parser("web", help="启动 Web Dashboard 服务（默认仅 127.0.0.1）")
    p_web.add_argument("--host", default=config.web_host)
    p_web.add_argument("--port", type=int, default=config.web_port)

    p_doc = sub.add_parser("doctor", help="运行发现与环境自检")
    p_doc.add_argument("--json", action="store_true")

    p_ls = sub.add_parser("list", help="列出所有会话")
    p_ls.add_argument("--json", action="store_true")
    p_ls.add_argument("--online", action="store_true")

    p_jmp = sub.add_parser("jump", help="精准跳转到指定会话")
    p_jmp.add_argument("provider", choices=["claude", "codex", "agy"])
    p_jmp.add_argument("session_id")
    p_jmp.add_argument("--client", required=True)

    p_ret = sub.add_parser("_tmux-return", help=argparse.SUPPRESS)
    p_ret.add_argument("client_tty")

    ns = parser.parse_args(args_in)
    if ns.cmd in (None, "desk"):
        return _cmd_desk(config)
    if ns.cmd == "tui":
        return _cmd_tui(config, once=ns.once, width=ns.width, height=ns.height)
    if ns.cmd == "web":
        return _cmd_web(config, host=ns.host, port=ns.port)
    if ns.cmd == "doctor":
        return _cmd_doctor(config, as_json=ns.json)
    if ns.cmd == "list":
        return _cmd_list(config, as_json=ns.json, online_only=ns.online)
    if ns.cmd == "jump":
        return _cmd_jump(config, ns.provider, ns.session_id, ns.client)
    if ns.cmd == "_tmux-return":
        return _cmd_tmux_return(config, ns.client_tty)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
