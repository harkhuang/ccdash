"""CCDash 命令行主入口。

用法：
  ccdash                    # 启动或连接共享 tmux DASH 工作台（等同 ccdash desk）
  ccdash desk               # 启动或连接共享 tmux DASH 工作台
  ccdash shell [...]        # 在专用 tmux 中启动与网页实时共享的交互式 Shell 终端
  ccdash attach <session>   # 直接附着或切换到任意共享终端会话（含网页端新建的会话）
  ccdash tui [--once]       # 在当前终端直接运行 TUI（--once 输出单帧用于检查）
  ccdash start claude [...] # 在专用 tmux 中启动可共享的原生 Claude Code
  ccdash start codex [...]  # 在专用 tmux 中启动可共享的原生 Codex CLI
  ccdash start shell [...]  # 在专用 tmux 中启动可共享的普通 Shell
  ccdash takeover <provider> <sid> [--force]  # 终止外部只读进程并在托管终端 resume 接管
  ccdash hooks install|uninstall|status      # 管理 shell 透明托管钩子
  ccdash web [--port 18799] # 启动 Web Dashboard 后端（默认仅监听 127.0.0.1）
  ccdash doctor [--json]    # 运行环境、进程发现与 tmux 自检
  ccdash list [--json]      # 列出所有发现的 Claude / Codex / Shell 会话
  ccdash jump <provider> <sid> --client <tty>  # 执行精准定向跳转
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import time
from pathlib import Path
from typing import Optional

from . import __version__
from .config import CCDashConfig
from .core.service import CCDashService
from .core.hooks import hook_status, install_hooks, uninstall_hooks
from .core.orchestrator import load_spec_file
from .core.takeover import takeover_external
from .tmux_ctrl.jump import execute_jump
from .tmux_ctrl.launcher import start_managed_session, start_transparent_session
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


def _cmd_start(
    config: CCDashConfig,
    provider: str,
    extra: list[str],
    detach: bool,
    cwd: Optional[str],
    transparent: bool = False,
) -> int:
    try:
        if transparent:
            sess, pane, rc = start_transparent_session(config, provider, extra, cwd=cwd)
            return rc
        sess, pane = start_managed_session(config, provider, extra, cwd=cwd, detach=detach)
        if detach:
            print(json.dumps({"ok": True, "provider": provider, "session": sess, "pane": pane}, ensure_ascii=False))
        return 0
    except (TmuxError, ValueError) as exc:
        print(f"启动受管 {provider} 失败: {exc}", file=sys.stderr)
        return 1


def _cmd_pane_exit(config: CCDashConfig, rc: int) -> int:
    try:
        TmuxController(config).cleanup_after_pane_exit()
    except Exception:
        pass
    return 0


def _cmd_takeover(config: CCDashConfig, provider: str, session_id: str, force: bool, as_json: bool) -> int:
    svc = CCDashService(config)
    res = takeover_external(svc, provider, session_id, force=force)
    if as_json:
        print(json.dumps(res.to_dict(), ensure_ascii=False))
    else:
        if res.ok:
            print(f"接管成功: {provider}:{session_id} 原PID={res.killed_pid} -> tmux {res.tmux_session}/{res.tmux_pane}")
        else:
            print(f"接管失败: {res.reason}", file=sys.stderr)
    return 0 if res.ok else 1


def _cmd_attach(config: CCDashConfig, session_name: str) -> int:
    ctrl = TmuxController(config)
    try:
        return ctrl.attach_or_switch_session(session_name)
    except TmuxError as exc:
        print(f"连接共享终端失败: {exc}", file=sys.stderr)
        return 1


def _cmd_hooks(
    config: CCDashConfig,
    action: str,
    *,
    force: bool,
    shell: Optional[str],
    ccdash_bin: Optional[str],
    auto_shell: bool,
    as_json: bool,
) -> int:
    home = config.home_dir
    if action == "install":
        res = install_hooks(home, ccdash_bin=ccdash_bin, shell=shell, force=force, auto_shell=auto_shell)
    elif action == "uninstall":
        res = uninstall_hooks(home, shell=shell)
    elif action == "status":
        st = hook_status(home)
        if as_json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
        else:
            print(f"透明托管钩子: {'已安装' if st['installed'] else '未安装'}")
            for f in st["files"]:
                conf = len(f.get("conflicts") or [])
                print(f"  {f['shell']}: {f['rc_file']} exists={f['exists']} installed={f['installed']} conflicts={conf}")
                for c in f.get("conflicts") or []:
                    print(f"    冲突 {c['path']}:{c['line_no']}: {c['line']}")
        return 0
    else:
        print(f"未知 hooks 动作: {action}", file=sys.stderr)
        return 2
    if as_json:
        print(json.dumps(res.to_dict(), ensure_ascii=False))
    else:
        stream = sys.stdout if res.ok else sys.stderr
        print(res.message, file=stream)
        for c in res.conflicts:
            print(f"  冲突 {c.path}:{c.line_no}: {c.line.strip()}", file=stream)
    return 0 if res.ok else 1


def _print_orch_graph(g: dict, *, with_events: bool = False) -> None:
    print(f"任务图 {g['id']} · {g['name']} [{g['status']}]  cwd={g.get('cwd')} 并发上限={g.get('max_concurrency')}")
    if g.get("goal"):
        print(f"  目标: {g['goal']}")
    counts = g.get("counts") or {}
    print("  统计: " + " ".join(f"{k}={v}" for k, v in counts.items() if v))
    for t in g.get("tasks", []):
        deps = ",".join(t.get("depends_on") or []) or "-"
        extra = ""
        if t.get("tmux_session"):
            extra += f" tmux={t['tmux_session']}/{t.get('tmux_pane') or '-'}"
        if t.get("assigned_session_id"):
            extra += f" sid={t['assigned_session_id'][:12]}"
        if t.get("last_error") and t["status"] not in ("ready", "pending"):
            extra += f" err={t['last_error']}"
        print(
            f"  [{t['status']:16}] {t['task_key']:18} {t['provider']:6} prio={t.get('priority', 0)} "
            f"retry={t.get('retry_count', 0)}/{t.get('max_retries', 0)} deps={deps}{extra}"
        )
    if with_events:
        print("  最近事件:")
        for ev in (g.get("events") or [])[-20:]:
            ts = ev.get("timestamp_ms", 0) / 1000.0
            tk = f"[{ev.get('task_key')}] " if ev.get("task_key") else ""
            print(f"    {datetime.datetime.fromtimestamp(ts).strftime('%H:%M:%S')} {ev.get('kind')} {tk}{ev.get('message', '')}")


def _cmd_orch(config: CCDashConfig, ns: argparse.Namespace) -> int:
    svc = CCDashService(config)
    orch = svc.orchestrator
    action = getattr(ns, "orch_cmd", None)
    as_json = bool(getattr(ns, "json", False))
    try:
        if action == "list":
            graphs = orch.list_graphs()
            if as_json:
                print(json.dumps(graphs, ensure_ascii=False, indent=2))
            else:
                for g in graphs:
                    counts = g.get("counts") or {}
                    cstr = " ".join(f"{k}={v}" for k, v in counts.items() if v)
                    print(f"{g['id']:16} [{g['status']:9}] {g['name']}  任务数={g.get('task_total', 0)} {cstr}")
            return 0
        if action == "show":
            g = orch.get_graph(ns.graph_id)
            if not g:
                print(f"未找到任务图: {ns.graph_id}", file=sys.stderr)
                return 1
            if as_json:
                print(json.dumps(g, ensure_ascii=False, indent=2))
            else:
                _print_orch_graph(g, with_events=True)
            return 0
        if action == "create":
            spec = load_spec_file(Path(ns.file))
            graph = orch.create_graph(spec, activate=not ns.draft)
            if as_json:
                print(json.dumps(graph, ensure_ascii=False, indent=2))
            else:
                _print_orch_graph(graph)
            return 0
        if action == "plan":
            graph = orch.plan_goal(
                ns.goal,
                provider=ns.provider,
                cwd=ns.cwd,
                name=ns.name,
                activate=ns.activate,
            )
            if as_json:
                print(json.dumps(graph, ensure_ascii=False, indent=2))
            else:
                print("规划器已生成草稿任务图（确认后 activate 才会开始执行）：")
                _print_orch_graph(graph)
            return 0
        if action == "tick":
            summary = orch.tick()
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        if action == "run":
            try:
                while True:
                    summary = orch.tick()
                    if not as_json:
                        print(json.dumps(summary, ensure_ascii=False), flush=True)
                    time.sleep(max(0.2, ns.interval))
            except KeyboardInterrupt:
                return 0
        if action in ("activate", "pause", "resume", "cancel"):
            if action == "activate":
                g = orch.activate_graph(ns.graph_id)
            elif action == "pause":
                g = orch.pause_graph(ns.graph_id)
            elif action == "resume":
                g = orch.resume_graph(ns.graph_id)
            else:
                g = orch.cancel_graph(ns.graph_id)
            if as_json:
                print(json.dumps(g, ensure_ascii=False, indent=2))
            else:
                _print_orch_graph(g)
            return 0
        if action == "approve":
            t = orch.approve_task(ns.graph_id, ns.task_key)
        elif action == "reject":
            t = orch.reject_task(ns.graph_id, ns.task_key, reason=ns.reason or "")
        elif action == "retry":
            t = orch.retry_task(ns.graph_id, ns.task_key)
        elif action == "complete":
            t = orch.complete_task(ns.graph_id, ns.task_key, result=ns.result or "")
        elif action == "fail":
            t = orch.fail_task(ns.graph_id, ns.task_key, reason=ns.reason or "")
        else:
            print("未知 orch 子命令", file=sys.stderr)
            return 2
        if as_json:
            print(json.dumps(t, ensure_ascii=False, indent=2))
        else:
            print(f"任务 {t['task_key']} 状态更新为 {t['status']}")
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"编排操作失败: {exc}", file=sys.stderr)
        return 1


def _print_bot_message(msg: dict, *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(msg, ensure_ascii=False, indent=2))
        return
    print(f"总控 Bot（#{msg.get('id')} [{msg.get('status')}] brain={msg.get('brain_source') or '-'}）：{msg.get('bot_reply', '')}")
    actions = msg.get("proposed_actions") or []
    if actions:
        print("待确认动作：")
        for i, a in enumerate(actions, 1):
            flag = "有效" if a.get("valid", True) else f"无效: {a.get('error') or '校验失败'}"
            print(f"  {i}. [{a.get('risk', 'normal')}] {a.get('summary') or a.get('action')}  ({flag})")
    results = msg.get("results") or []
    if results:
        print("执行结果：")
        for r in results:
            st = "OK" if r.get("ok") else f"FAIL: {r.get('error') or '失败'}"
            print(f"  - {r.get('summary') or r.get('action')}: {st}")


def _cmd_bot(config: CCDashConfig, ns: argparse.Namespace) -> int:
    svc = CCDashService(config)
    bot = svc.control_bot
    action = getattr(ns, "bot_cmd", None)
    as_json = bool(getattr(ns, "json", False))
    try:
        if action == "ask":
            text = " ".join(ns.text).strip()
            msg = bot.ask(text, graph_id=ns.graph, provider=ns.provider, session_id=ns.session)
            _print_bot_message(msg, as_json=as_json)
            if msg.get("proposed_actions") and not ns.json:
                if ns.confirm:
                    confirmed = bot.confirm(int(msg["id"]))
                    print("已确认执行：")
                    _print_bot_message(confirmed, as_json=False)
                else:
                    print(f"确认执行请运行：ccdash bot confirm {msg['id']}（或 cancel {msg['id']} 放弃）")
            elif msg.get("proposed_actions") and ns.confirm:
                confirmed = bot.confirm(int(msg["id"]))
                print(json.dumps(confirmed, ensure_ascii=False, indent=2))
            return 0
        if action == "confirm":
            msg = bot.confirm(int(ns.message_id))
            _print_bot_message(msg, as_json=as_json)
            return 0
        if action == "cancel":
            msg = bot.cancel(int(ns.message_id))
            _print_bot_message(msg, as_json=as_json)
            return 0
        if action == "history":
            msgs = bot.history(limit=ns.limit, session_id=ns.session)
            if as_json:
                print(json.dumps(msgs, ensure_ascii=False, indent=2))
            else:
                for m in msgs:
                    _print_bot_message(m, as_json=False)
                    print()
            return 0
        if action == "chat":
            print("总控 Bot 对话模式（输入 exit/quit 退出；变更动作需确认后才执行）")
            while True:
                try:
                    text = input("你> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if not text:
                    continue
                if text.lower() in ("exit", "quit", "/exit"):
                    break
                try:
                    msg = bot.ask(text, graph_id=ns.graph, provider=ns.provider, session_id=ns.session)
                except (ValueError, RuntimeError) as exc:
                    print(f"错误: {exc}")
                    continue
                _print_bot_message(msg, as_json=False)
                if msg.get("proposed_actions"):
                    ans = input("确认执行以上动作？[y/N] ").strip().lower()
                    if ans in ("y", "yes"):
                        confirmed = bot.confirm(int(msg["id"]))
                        _print_bot_message(confirmed, as_json=False)
                    else:
                        print(f"已保留待确认（ccdash bot confirm {msg['id']} 可稍后执行）")
            return 0
        print("未知 bot 子命令", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError) as exc:
        print(f"总控 Bot 操作失败: {exc}", file=sys.stderr)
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
    print(f"  OS 进程 : Claude={d['os_claude_procs']}  Codex交互={d['os_codex_interactive_procs']}  Codex守护(忽略)={d['os_codex_daemon_procs_ignored']}")
    print(f"  发现会话: 总计={d['total_discovered_sessions']} (Claude={d['claude_sessions']}, Codex={d['codex_sessions']})  在线={d['online_sessions']}  可跳={d['jumpable_sessions']}  待关联={d['unlinked_processes']}")
    print(f"  tmux({tm['socket']}): running={tm['server_running']} desk={tm['desk_exists']} panes={tm['pane_count']} clients={tm['client_count']}")
    if tm.get("version_check_available", True):
        print(
            f"  tmux 版本: {tm.get('version') or '未知'} (要求 >= {tm.get('min_required')}, ok={tm.get('version_ok')})  binary={tm.get('binary') or '-'}"
        )
    hk = rep.get("hooks") or {}
    print(f"  透明托管钩子: {'已安装' if hk.get('installed') else '未安装 (运行 ccdash hooks install)'}")
    if rep["online_details"]:
        print("\n在线实例核验:")
        for item in rep["online_details"]:
            flag = "[进入]" if item["can_jump"] else ("[可接管]" if item.get("can_takeover") else "[只读]")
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

    # 特殊处理 `ccdash start claude|codex|shell [...]` 与 `ccdash shell [...]`，避免 argparse 吞掉透传参数
    if args_in[0] in ("start", "shell"):
        if args_in[0] == "shell":
            provider = "shell"
            rest = args_in[1:]
        else:
            if len(args_in) < 2 or args_in[1] not in ("claude", "codex", "shell"):
                print("用法: ccdash start <claude|codex|shell> [--detach] [--cwd DIR] [-- 原生参数...]", file=sys.stderr)
                return 2
            provider = args_in[1]
            rest = args_in[2:]
        detach = False
        transparent = False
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
            elif tok == "--transparent":
                transparent = True
                i += 1
            elif tok == "--cwd" and i + 1 < len(rest):
                cwd = rest[i + 1]
                i += 2
            else:
                extra.append(tok)
                i += 1
        return _cmd_start(config, provider, extra, detach=detach, cwd=cwd, transparent=transparent)

    parser = argparse.ArgumentParser(prog="ccdash", description="CCDash 个人 AI 多 Agent 总控工作台")
    parser.add_argument("--version", action="version", version=f"ccdash {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("desk", help="进入或创建共享 tmux DASH 工作台")

    p_att = sub.add_parser("attach", help="附着或切换到指定共享终端会话（含网页新建终端）")
    p_att.add_argument("session_name", help="目标 tmux 会话名（如 sh-ccdash-174500-123）")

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
    p_jmp.add_argument("provider", choices=["claude", "codex", "shell"])
    p_jmp.add_argument("session_id")
    p_jmp.add_argument("--client", required=True)

    p_tk = sub.add_parser("takeover", help="终止外部只读进程并在托管终端原生 resume 接管")
    p_tk.add_argument("provider", choices=["claude", "codex"])
    p_tk.add_argument("session_id")
    p_tk.add_argument("--force", action="store_true", help="原进程正在工作时强制接管（可能丢失本轮输出）")
    p_tk.add_argument("--json", action="store_true")

    p_hk = sub.add_parser("hooks", help="管理 shell 透明托管钩子")
    p_hk.add_argument("action", choices=["install", "uninstall", "status"])
    p_hk.add_argument("--force-hook", action="store_true", help="覆盖已有的 claude/codex 别名或函数（谨慎）")
    p_hk.add_argument("--auto-shell", action="store_true", help="新开交互终端时自动进入共享 tmux Shell 会话池")
    p_hk.add_argument("--shell", choices=["bash", "zsh"], default=None)
    p_hk.add_argument("--bin", dest="hook_bin", default=None, help="注入到钩子中的 ccdash 可执行路径")
    p_hk.add_argument("--json", action="store_true")

    p_ret = sub.add_parser("_tmux-return", help=argparse.SUPPRESS)
    p_ret.add_argument("client_tty")

    p_pe = sub.add_parser("_pane-exit", help=argparse.SUPPRESS)
    p_pe.add_argument("--rc", type=int, default=0)

    # ── 任务编排与总控调度 ──
    p_orch = sub.add_parser("orch", help="任务编排与总控调度（任务图/DAG/审批/重试/自然语言规划）")
    orch_sub = p_orch.add_subparsers(dest="orch_cmd")

    o_list = orch_sub.add_parser("list", help="列出任务图")
    o_list.add_argument("--json", action="store_true")

    o_show = orch_sub.add_parser("show", help="查看任务图详情与事件")
    o_show.add_argument("graph_id")
    o_show.add_argument("--json", action="store_true")

    o_create = orch_sub.add_parser("create", help="从 JSON/YAML 声明创建任务图")
    o_create.add_argument("file")
    o_create.add_argument("--draft", action="store_true", help="仅创建草稿，不立即激活")
    o_create.add_argument("--json", action="store_true")

    o_plan = orch_sub.add_parser("plan", help="自然语言目标 -> 总控规划器生成 DAG 草稿")
    o_plan.add_argument("goal")
    o_plan.add_argument("--provider", choices=["claude", "codex"], default="claude")
    o_plan.add_argument("--cwd", default=None)
    o_plan.add_argument("--name", default=None)
    o_plan.add_argument("--activate", action="store_true", help="规划后直接激活（默认存为待确认草稿）")
    o_plan.add_argument("--json", action="store_true")

    o_tick = orch_sub.add_parser("tick", help="执行一次调度 tick")
    o_tick.add_argument("--json", action="store_true")

    o_run = orch_sub.add_parser("run", help="前台持续运行调度器")
    o_run.add_argument("--interval", type=float, default=1.0)
    o_run.add_argument("--json", action="store_true")

    for act in ("activate", "pause", "resume", "cancel"):
        oa = orch_sub.add_parser(act, help=f"{act} 任务图")
        oa.add_argument("graph_id")
        oa.add_argument("--json", action="store_true")

    for act in ("approve", "reject", "retry"):
        oa = orch_sub.add_parser(act, help=f"任务操作: {act}")
        oa.add_argument("graph_id")
        oa.add_argument("task_key")
        if act == "reject":
            oa.add_argument("--reason", default="")
        oa.add_argument("--json", action="store_true")

    for act in ("complete", "fail"):
        oa = orch_sub.add_parser(act, help=f"人工标记任务 {act}")
        oa.add_argument("graph_id")
        oa.add_argument("task_key")
        if act == "complete":
            oa.add_argument("--result", default="")
        else:
            oa.add_argument("--reason", default="")
        oa.add_argument("--json", action="store_true")

    p_bot = sub.add_parser("bot", help="对话式总控 Bot：自然语言查询与指挥（动作需人工确认）")
    bot_sub = p_bot.add_subparsers(dest="bot_cmd")

    b_ask = bot_sub.add_parser("ask", help="向总控 Bot 提问/下令")
    b_ask.add_argument("text", nargs="+")
    b_ask.add_argument("--graph", default=None, help="焦点任务图 id")
    b_ask.add_argument("--provider", choices=["claude", "codex"], default=None)
    b_ask.add_argument("--session", default="default")
    b_ask.add_argument("--confirm", action="store_true", help="生成动作后立即确认执行")
    b_ask.add_argument("--json", action="store_true")

    b_chat = bot_sub.add_parser("chat", help="交互式总控对话（动作逐条确认）")
    b_chat.add_argument("--graph", default=None)
    b_chat.add_argument("--provider", choices=["claude", "codex"], default=None)
    b_chat.add_argument("--session", default="default")

    b_confirm = bot_sub.add_parser("confirm", help="确认执行某条总控响应的待确认动作")
    b_confirm.add_argument("message_id")
    b_confirm.add_argument("--json", action="store_true")

    b_cancel = bot_sub.add_parser("cancel", help="取消某条待确认动作")
    b_cancel.add_argument("message_id")
    b_cancel.add_argument("--json", action="store_true")

    b_hist = bot_sub.add_parser("history", help="查看总控对话历史")
    b_hist.add_argument("--limit", type=int, default=20)
    b_hist.add_argument("--session", default="default")
    b_hist.add_argument("--json", action="store_true")

    ns = parser.parse_args(args_in)
    if ns.cmd in (None, "desk"):
        return _cmd_desk(config)
    if ns.cmd == "attach":
        return _cmd_attach(config, ns.session_name)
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
    if ns.cmd == "orch":
        return _cmd_orch(config, ns)
    if ns.cmd == "bot":
        return _cmd_bot(config, ns)
    if ns.cmd == "takeover":
        return _cmd_takeover(config, ns.provider, ns.session_id, force=ns.force, as_json=ns.json)
    if ns.cmd == "hooks":
        return _cmd_hooks(
            config,
            ns.action,
            force=ns.force_hook,
            shell=ns.shell,
            ccdash_bin=ns.hook_bin,
            auto_shell=ns.auto_shell,
            as_json=ns.json,
        )
    if ns.cmd == "_tmux-return":
        return _cmd_tmux_return(config, ns.client_tty)
    if ns.cmd == "_pane-exit":
        return _cmd_pane_exit(config, ns.rc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
