"""CCDash 命令行（刻意极简）。

日常使用只需要原生命令：直接运行 `claude` / `codex` / `agy`（`ccdash setup` 一次后自动共享给网页与其他终端）。

  ccdash setup [--uninstall]  安装/卸载 claude、codex、agy 的共享 shim
  ccdash ls                   列出共享中的会话
  ccdash attach [名称]        在另一个终端加入同一个会话（Ctrl-b d 脱离，不结束会话）
  ccdash web [--port N]       启动 Web（读取同一批会话，并可向其发送消息）
  ccdash run <agent> [参数]   shim 内部入口（等价于直接运行 agent）
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional

from . import __version__
from .config import CCDashConfig
from .tmux_ctrl.launcher import PROVIDERS, cmd_attach, cmd_ls, run_agent, setup


def _cmd_web(config: CCDashConfig, host: str, port: int) -> int:
    import uvicorn

    from .web.api import create_app

    uvicorn.run(create_app(config), host=host, port=port, log_level="info")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    config = CCDashConfig.from_env()

    # `run` 必须原样透传 agent 参数，不能交给 argparse
    if args_in and args_in[0] == "run":
        if len(args_in) < 2 or args_in[1] not in PROVIDERS:
            print(f"用法: ccdash run <{'|'.join(PROVIDERS)}> [agent 参数...]", file=sys.stderr)
            return 2
        return run_agent(config, args_in[1], args_in[2:])

    parser = argparse.ArgumentParser(prog="ccdash", description="多终端 + Web 共享原生 Claude/Codex/Agy 会话")
    parser.add_argument("--version", action="version", version=f"ccdash {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_setup = sub.add_parser("setup", help="安装共享 shim，之后直接运行 claude/codex 即自动共享")
    p_setup.add_argument("--uninstall", action="store_true")
    sub.add_parser("ls", help="列出共享中的会话")
    p_att = sub.add_parser("attach", help="在当前终端加入共享会话")
    p_att.add_argument("name", nargs="?")
    p_web = sub.add_parser("web", help="启动 Web 服务（默认仅 127.0.0.1）")
    p_web.add_argument("--host", default=config.web_host)
    p_web.add_argument("--port", type=int, default=config.web_port)

    ns = parser.parse_args(args_in)
    if ns.cmd == "setup":
        return setup(config, uninstall=ns.uninstall)
    if ns.cmd == "ls":
        return cmd_ls(config)
    if ns.cmd == "attach":
        return cmd_attach(config, ns.name)
    return _cmd_web(config, host=ns.host, port=ns.port)


if __name__ == "__main__":
    raise SystemExit(main())
