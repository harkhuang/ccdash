"""CCDash 命令行（仅支持 Claude Code 多端原生同步）。

日常使用只需要原生命令：直接运行 `claude`（`ccdash setup` 一次后自动共享给 Web 页面与其他终端）。

  ccdash setup [--uninstall]  安装/卸载 claude 共享 shim
  ccdash ls                   列出共享中的 Claude 会话
  ccdash attach [名称]        在另一个终端加入同一个会话（Ctrl-b d 脱离，不结束会话）
  ccdash web [--port N]       启动 Web（原生同步终端 + 对话浏览 + Token 统计）
  ccdash run claude [参数]    shim 内部入口（等价于直接运行 claude）
"""

from __future__ import annotations

import argparse
import sys
from typing import Optional

from . import __version__
from .config import CCDashConfig
from .tmux_ctrl.launcher import PROVIDERS, cmd_attach, cmd_ls, run_agent, setup


def _cmd_web(config: CCDashConfig, host: str, port: int, password: Optional[str]) -> int:
    import uvicorn

    from .web.api import create_app

    effective_pwd = config.web_password if password is None else password.strip()
    uvicorn.run(
        create_app(config, web_password=effective_pwd),
        host=host,
        port=port,
        log_level="info",
        timeout_graceful_shutdown=2,
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    config = CCDashConfig.from_env()

    if args_in and args_in[0] == "run":
        if len(args_in) < 2 or args_in[1] not in PROVIDERS:
            print("用法: ccdash run claude [claude 参数...]", file=sys.stderr)
            return 2
        return run_agent(config, args_in[1], args_in[2:])

    parser = argparse.ArgumentParser(prog="ccdash", description="多终端 + Web 原生同步 Claude Code 会话")
    parser.add_argument("--version", action="version", version=f"ccdash {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_setup = sub.add_parser("setup", help="安装共享 shim，之后直接运行 claude 即自动多端同步")
    p_setup.add_argument("--uninstall", action="store_true")
    sub.add_parser("ls", help="列出共享中的 Claude 会话")
    p_att = sub.add_parser("attach", help="在当前终端加入共享会话")
    p_att.add_argument("name", nargs="?")
    p_web = sub.add_parser("web", help="启动 Web 服务（支持指定端口与访问密码）")
    p_web.add_argument("--host", default=config.web_host, help="监听地址（默认 0.0.0.0）")
    p_web.add_argument("--port", "-p", type=int, default=config.web_port, help="监听端口（默认 18799）")
    p_web.add_argument("--password", "--pwd", default=None, help="访问密码（留空或省略则不启用密码保护）")

    ns = parser.parse_args(args_in)
    if ns.cmd == "setup":
        return setup(config, uninstall=ns.uninstall)
    if ns.cmd == "ls":
        return cmd_ls(config)
    if ns.cmd == "attach":
        return cmd_attach(config, ns.name)
    return _cmd_web(config, host=ns.host, port=ns.port, password=ns.password)


if __name__ == "__main__":
    raise SystemExit(main())
