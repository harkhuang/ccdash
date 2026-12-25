"""CCDash Messages 改版同组长对话隔离测试集。

覆盖 ANTIGRAVITY.md 全部验收项（纯合成数据，不含任何真实对话或隐私）：
1. Claude / Atlas (release/v1.4) — 11 轮长对话、可进入 tmux、未读、含长代码/表格/引用/工具过程/恶意 HTML 文本样本
2. Codex  / Atlas (feat/cache)   — 6 轮长对话、等待人工确认 (waiting / request_user_input)、可进入 tmux、未读、同名项目隔离
3. Claude / Beacon (fix/retry)   — 4 轮对话、普通 SSH 只读、未读、测试只读原因与会话切换草稿隔离
4. Codex  / Beacon (perf/index)  — 5 轮长对话、可进入 tmux、已读、与 Claude/Atlas 共享短 ID 前缀 (`shared88-`)
5. Claude / Cedar  (main)        — 0 条消息空记录、今日新开在线只读、测试空记录提示
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ccdash.config import CCDashConfig
from ccdash.core.proc_scan import ProcInfo
from ccdash.core.service import CCDashService
from ccdash.tmux_ctrl.server import TmuxPaneInfo

SID_CLAUDE_ATLAS = "shared88-1111-4aaa-8bbb-0000000000a1"
SID_CODEX_ATLAS = "01988800-1111-7aaa-8bbb-0000000000x1"
SID_CLAUDE_BEACON = "shared88-2222-4aaa-8bbb-0000000000b1"
SID_CODEX_BEACON = "01988800-2222-7aaa-8bbb-0000000000x2"
SID_CLAUDE_CEDAR = "cc000099-3333-4aaa-8bbb-0000000000c1"


class StaticTmux:
    def __init__(self, socket: str, panes: list[TmuxPaneInfo]):
        self.socket = socket
        self.desk_session = "ccdash-desk"
        self._panes = panes

    def server_running(self) -> bool:
        return True

    def has_session(self, name: str):
        return (True, None)

    def list_panes(self) -> list[TmuxPaneInfo]:
        return list(self._panes)

    def list_clients(self):
        return {}


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def _write_claude_reg(
    claude_dir: Path, pid: int, proc_start: str, sid: str, cwd: str, status: str, ts_ms: int
) -> None:
    p = claude_dir / "sessions" / f"{pid}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "pid": pid,
                "procStart": proc_start,
                "sessionId": sid,
                "cwd": cwd,
                "status": status,
                "startedAt": ts_ms,
                "updatedAt": ts_ms,
                "statusUpdatedAt": ts_ms,
            }
        ),
        encoding="utf-8",
    )


def build_long_dialog_dataset(
    base_dir: Path,
) -> tuple[CCDashConfig, CCDashService, dict[str, Path]]:
    home = base_dir / "home"
    data = base_dir / "data"
    claude_dir = home / ".claude"
    codex_dir = home / ".codex"
    for d in (
        claude_dir / "sessions",
        claude_dir / "projects",
        codex_dir / "sessions",
        codex_dir / "thread-writer-locks",
        data / "managed",
    ):
        d.mkdir(parents=True, exist_ok=True)

    cfg = CCDashConfig(
        home_dir=home,
        data_dir=data,
        db_path=data / "ccdash.sqlite",
        managed_dir=data / "managed",
        jump_log_path=data / "jump.log",
        claude_dir=claude_dir,
        codex_dir=codex_dir,
        tmux_socket="ccdash-reader-qa",
        desk_session_name="ccdash-desk",
        web_host="127.0.0.1",
        web_port=18891,
        refresh_interval_ms=1500,
        message_poll_ms=500,
    )

    now = datetime.now()
    base_dt = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    if base_dt.date() != now.date():
        base_dt = now.replace(hour=0, minute=5, second=0, microsecond=0)
    t0 = int(base_dt.timestamp() * 1000)

    # ── 1. Claude / Atlas：11 轮长对话（含长代码、表格、引用、工具过程、恶意 HTML 文本）──
    claude_atlas_path = claude_dir / "projects" / "-workspace-Atlas" / f"{SID_CLAUDE_ATLAS}.jsonl"
    claude_atlas_rows: list[dict[str, Any]] = []
    historical_pairs = [
        (
            "先盘点 release/v1.4 涉及的所有提交，不要执行任何合并。",
            "已盘点 `release/v1.4` 相比主干的 9 个提交，分为检索入口、配置校验和文档三类。当前仅做只读梳理，未修改任何分支。",
            [{"type": "tool_use", "name": "Bash", "input": {"command": "git log --oneline main..release/v1.4"}}],
        ),
        (
            "核对检索入口的参数白名单逻辑，看看有没有遗漏字段。",
            "检查了 `router/search.py`：白名单已覆盖 `q`、`provider`、`project`、`unread_only`，但缺少对分页 `limit` 上限的显式校验，建议固定上限为 500。",
            [{"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/router/search.py"}}],
        ),
        (
            "把异常输入测试样本整理一下，包括含 HTML 标签的原始文本。",
            "已补充恶意 HTML 样本回归：`payload` 字段原样透传纯文本，例如 `<img src=x onerror=\"window.__xss_hit=1\"><script>window.__xss_hit=2</script><b>纯文本不应加粗</b>`。前端渲染和笔记导出都必须按文本转义。",
            [{"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/tests/test_escape.py"}}],
        ),
        (
            "检查缓存失效策略，确认热刷新不会重复扫描未修改日志。",
            "核对 `indexer/scanner.py`：命中 `(inode, mtime_ns, size)` 三元组时直接走进程内 L1 缓存，不触发 SQLite 查询与 JSON 解析。",
            [{"type": "tool_use", "name": "Grep", "input": {"pattern": "st_mtime_ns", "path": "/workspace/Atlas/indexer"}}],
        ),
        (
            "查看 MR !71 和 !72 的流水线状态以及目标分支。",
            "流水线核对结果：\n- `!71` 目标分支 `master`，CI 全部通过，人工评审已批准。\n- `!72` 目标分支 `release/v1.4`，CI 全部通过，但人工批准仍为空。",
            [{"type": "tool_use", "name": "Bash", "input": {"command": "glab mr list --state opened"}}],
        ),
        (
            "核对数据库迁移脚本，确认 SQLite 单调水位升级不会丢失已有已读记录。",
            "已核对 `db/migrations.py`：表 `read_states` 仅新增列且使用 `CREATE TABLE IF NOT EXISTS`，已有 `(provider, session_id)` 水位行完全保留。",
            [{"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/db/migrations.py"}}],
        ),
        (
            "排查一下长对话展开时的滚动性能，看看有没有不必要的重排。",
            "定位到每次 SSE 心跳都会重建消息数组引用导致列表整块重渲染。建议按 `(message_id, ordinal, text_len)` 对比后再更新状态。",
            [{"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/web/MessageList.tsx"}}],
        ),
        (
            "检查前端窄屏 390px 下的长代码行和宽表格，会不会撑宽整页。",
            "实测窄屏下未设置 `min-w-0` 的 flex 容器会被超长代码行撑出横向滚动条。必须给阅读主列加 `min-w-0` 并让 `<pre>` 和表格包装层各自 `overflow-x: auto`。",
            [{"type": "tool_use", "name": "Grep", "input": {"pattern": "overflow-x", "path": "/workspace/Atlas/web"}}],
        ),
        (
            "对比重构前后的核心指标，整理成表格。",
            "### 发布前指标核对表\n\n| 检查项 | 现状 | 目标值 | 备注 |\n|---|---|---|---|\n| 右栏阅读区占比 (1440px) | 58% | >= 70% | 收起全局侧栏为顶栏菜单 |\n| 1200px 右栏占比 | 56% | >= 70% | 左栏限制 clamp(248px,24vw,320px) |\n| 单行超长代码横滚 | 撑宽页面 | 仅代码区横滚 | 增加 min-w-0 与 pre 隔离 |\n| 落盘到渲染延迟 | ~850ms | < 1000ms | 保持 500ms SSE 增量推送 |",
            [{"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/docs/metrics.md"}}],
        ),
        (
            "给出一段完整的增量日志行读取参考代码，方便我直接核对边界处理。",
            "以下是严格按换行边界截断、避免半行 JSON 解析报错的增量读取实现：\n\n```python\ndef read_complete_jsonl_lines(path: Path, offset: int) -> tuple[list[bytes], int]:\n    # 超长代码行验证：确保在 390px / 900px / 1200px / 1440px 下仅代码块内部横向滚动而不撑宽整个页面 — long_line_overflow_guard_atlas_v1_4_abcdefghijklmnopqrstuvwxyz_0123456789\n    with path.open('rb') as handle:\n        handle.seek(offset)\n        raw = handle.read()\n    last_nl = raw.rfind(b'\\n')\n    if last_nl < 0:\n        return [], offset\n    chunk = raw[: last_nl + 1]\n    return chunk.splitlines(), offset + len(chunk)\n```\n\n> 注意：如果检测到文件被截断（`file_size < offset`）或 `inode` 变化，必须回退 `offset = 0` 并重新建立索引。",
            [{"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/indexer/reader.py"}}],
        ),
        (
            "检查当前提交和 MR 状态，总结版本收尾结论并标明尚未完成的项。",
            "## 版本收尾检查结果\n\n已完成 `release/v1.4` 全部只读核对，当前未执行任何合并或推送动作。\n\n1. **提交整理**：9 个提交已归类为 `feat`、`fix` 与 `docs`，无遗留未跟踪临时文件。\n2. **流水线核验**：\n   - `!71` 目标 `master` — CI 通过，已获人工批准。\n   - `!72` 目标 `release/v1.4` — CI 通过，**缺少人工批准记录**。\n3. **安全核查**：包含恶意文本 `<script>alert('xss')</script>` 与 `<img src=x onerror=alert(1)>` 的用例均按纯文本转义。\n\n| MR | 目标分支 | CI 状态 | 人工批准 | 当前合并状态 |\n|---|---|---|---|---|\n| `!71` | `master` | 通过 | 已批准 | 未合并 |\n| `!72` | `release/v1.4` | 通过 | 待补充 | 未合并 |\n\n> 复用提醒：发布前每次都必须分别核对目标分支、CI 结果、人工批准和合并状态四项，缺少人工批准时只报告缺失项，禁止自动执行合并。",
            [
                {"type": "tool_use", "name": "Bash", "input": {"command": "git status --short"}},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/workspace/Atlas/CHANGELOG.md"}},
                {"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q tests/test_release.py"}},
            ],
        ),
    ]

    for idx, (q, a, tools) in enumerate(historical_pairs, start=1):
        ts_u = t0 + idx * 60_000
        ts_a = ts_u + 18_000
        claude_atlas_rows.append(
            {
                "type": "user",
                "uuid": f"atlas-u-{idx:02d}",
                "sessionId": SID_CLAUDE_ATLAS,
                "cwd": "/workspace/Atlas",
                "gitBranch": "release/v1.4",
                "timestamp": ts_u,
                "message": {"role": "user", "content": q},
            }
        )
        content_blocks: list[dict[str, Any]] = [
            {"type": "thinking", "thinking": f"内部推理过程 #{idx}：绝不应被正文渲染或 Skill 提炼复制。"}
        ]
        content_blocks.extend(tools)
        content_blocks.append({"type": "text", "text": a})
        claude_atlas_rows.append(
            {
                "type": "assistant",
                "uuid": f"atlas-a-{idx:02d}",
                "sessionId": SID_CLAUDE_ATLAS,
                "cwd": "/workspace/Atlas",
                "timestamp": ts_a,
                "message": {
                    "id": f"atlas-msg-{idx:02d}",
                    "model": "claude-sonnet-4",
                    "stop_reason": "end_turn",
                    "content": content_blocks,
                    "usage": {
                        "input_tokens": 1200 + idx * 150,
                        "output_tokens": 380 + idx * 30,
                        "cache_read_input_tokens": 800,
                        "cache_creation_input_tokens": 120,
                    },
                },
            }
        )

    _write_claude_reg(claude_dir, 20001, "60001", SID_CLAUDE_ATLAS, "/workspace/Atlas", "idle", t0 + 12 * 60_000)
    _write_jsonl(claude_atlas_path, claude_atlas_rows)

    # ── 2. Codex / Atlas：6 轮长对话，真实 waiting 状态（request_user_input 待确认）──
    (codex_dir / "thread-writer-locks" / f"{SID_CODEX_ATLAS}.lock").write_text("lock", encoding="utf-8")
    codex_atlas_path = (
        codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T10-00-00-{SID_CODEX_ATLAS}.jsonl"
    )
    codex_atlas_rows: list[dict[str, Any]] = [
        {"timestamp": t0, "type": "session_meta", "payload": {"id": SID_CODEX_ATLAS, "cwd": "/workspace/Atlas", "git": {"branch": "feat/cache"}}},
        {"timestamp": t0 + 1000, "type": "event_msg", "payload": {"type": "task_started", "model_context_window": 258400}},
    ]
    codex_atlas_pairs = [
        ("梳理 Atlas 当前缓存层命中率低的原因。", "排查 `cache/layer.py` 后发现 key 拼接包含未归一化的查询参数顺序，导致同一请求反复穿透。"),
        ("把查询参数规范化后，估算内存增长上限。", "按日活 50K 键计算，规范化后热点键数量下降 38%，预计常驻内存控制在 180MB 以内。"),
        ("检查 Redis 连接池在突发流量下是否会阻塞事件循环。", "现有同步客户端在 `get_many` 批量拉取时会占用 worker 线程 12~35ms，高并发下容易形成队头阻塞。"),
        ("分别整理两个改造方案，对比延迟、复杂度和回滚成本。", "### 缓存架构备选方案\n\n| 维度 | 方案 A：Redis LRU 优化 | 方案 B：进程内 L1 + Redis L2 |\n|---|---|---|\n| P99 延迟 | 8.5 ms | 1.4 ms |\n| 一致性复杂度 | 低（单一数据源） | 中（需 Pub/Sub 失效广播） |\n| 回滚成本 | 1 分钟切回配置 | 需同步清理本地缓存开关 |"),
        ("把核心 L1 失效监听伪代码写出来让我评估。", "```typescript\nexport function subscribeInvalidation(channel: string, localCache: Map<string, CacheEntry>, onError: (err: Error) => void): () => void {\n  // 长行横滚验证：codex_cache_invalidation_subscription_handler_with_explicit_cleanup_and_backpressure_guard_0123456789\n  return () => localCache.clear()\n}\n```"),
        ("我需要先选方案再写代码，把待我决定的点列清楚。", "已完成所有只读分析与基准对比，未改动任何业务代码。\n\n请在原终端确认以下两项后再继续实施：\n1. 采用 **方案 A（纯 Redis LRU）** 还是 **方案 B（本地 L1 + Redis L2）**？\n2. 是否允许在测试环境执行 `pytest tests/test_cache_bench.py` 做 30 秒压测？"),
    ]
    for idx, (q, a) in enumerate(codex_atlas_pairs, start=1):
        ts_u = t0 + idx * 55_000
        ts_a = ts_u + 15_000
        codex_atlas_rows.append(
            {"timestamp": ts_u, "type": "response_item", "payload": {"type": "message", "role": "user", "id": f"xatlas-u-{idx}", "content": [{"type": "input_text", "text": q}]}}
        )
        codex_atlas_rows.append(
            {"timestamp": ts_u + 5000, "type": "response_item", "payload": {"type": "function_call", "name": "read_file", "arguments": json.dumps({"path": f"/workspace/Atlas/cache/step_{idx}.py"})}}
        )
        codex_atlas_rows.append(
            {"timestamp": ts_a, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": f"xatlas-a-{idx}", "status": "completed", "content": [{"type": "output_text", "text": a}]}}
        )
        codex_atlas_rows.append(
            {"timestamp": ts_a + 1000, "type": "token_usage_record", "payload": {"response_id": f"xatlas-r-{idx}", "model": "gpt-5.2-codex", "usage": {"input_tokens": 1400 + idx * 200, "cached_input_tokens": 600, "cache_write_input_tokens": 0, "output_tokens": 320, "reasoning_output_tokens": 80, "total_tokens": 1720 + idx * 200}}}
        )
    codex_atlas_rows.append(
        {"timestamp": t0 + 7 * 55_000, "type": "event_msg", "payload": {"type": "request_user_input", "reason": "需要你确认缓存方案（方案 A / 方案 B）并批准压测命令"}}
    )
    _write_jsonl(codex_atlas_path, codex_atlas_rows)

    # ── 3. Claude / Beacon：4 轮对话，普通 SSH 只读，未读 ──
    claude_beacon_path = claude_dir / "projects" / "-workspace-Beacon" / f"{SID_CLAUDE_BEACON}.jsonl"
    _write_claude_reg(claude_dir, 20002, "60002", SID_CLAUDE_BEACON, "/workspace/Beacon", "idle", t0 + 10 * 60_000)
    _write_jsonl(
        claude_beacon_path,
        [
            {"type": "user", "uuid": "b-u1", "sessionId": SID_CLAUDE_BEACON, "cwd": "/workspace/Beacon", "gitBranch": "fix/retry", "timestamp": t0 + 100_000, "message": {"role": "user", "content": "排查 Beacon 重试队列偶发超时问题"}},
            {"type": "assistant", "uuid": "b-a1", "sessionId": SID_CLAUDE_BEACON, "cwd": "/workspace/Beacon", "timestamp": t0 + 120_000, "message": {"id": "b-m1", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "text", "text": "已定位根因：指数退避缺少上限封顶，连续失败 9 次后单次等待超过 256 秒。"}], "usage": {"input_tokens": 900, "output_tokens": 210, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}},
            {"type": "user", "uuid": "b-u2", "sessionId": SID_CLAUDE_BEACON, "cwd": "/workspace/Beacon", "gitBranch": "fix/retry", "timestamp": t0 + 200_000, "message": {"role": "user", "content": "加上 30 秒封顶和抖动参数后跑一遍回归测试"}},
            {"type": "assistant", "uuid": "b-a2", "sessionId": SID_CLAUDE_BEACON, "cwd": "/workspace/Beacon", "timestamp": t0 + 240_000, "message": {"id": "b-m2", "model": "claude-sonnet-4", "stop_reason": "end_turn", "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "pytest -q tests/test_retry.py"}}, {"type": "text", "text": "已将退避上限收敛到 `max_backoff=30s` 并引入 `±15%` 随机抖动。12 条重试回归测试全部通过。"}], "usage": {"input_tokens": 1100, "output_tokens": 260, "cache_read_input_tokens": 400, "cache_creation_input_tokens": 0}}},
        ],
    )

    # ── 4. Codex / Beacon：5 轮对话，可进入 tmux，已读 ──
    (codex_dir / "thread-writer-locks" / f"{SID_CODEX_BEACON}.lock").write_text("lock", encoding="utf-8")
    codex_beacon_path = (
        codex_dir / "sessions" / "2026" / "12" / "22" / f"rollout-2026-12-22T10-15-00-{SID_CODEX_BEACON}.jsonl"
    )
    codex_beacon_rows: list[dict[str, Any]] = [
        {"timestamp": t0 + 50_000, "type": "session_meta", "payload": {"id": SID_CODEX_BEACON, "cwd": "/workspace/Beacon", "git": {"branch": "perf/index"}}},
        {"timestamp": t0 + 51_000, "type": "event_msg", "payload": {"type": "task_started", "model_context_window": 258400}},
    ]
    for i in range(1, 6):
        tu = t0 + 50_000 + i * 40_000
        codex_beacon_rows.append({"timestamp": tu, "type": "response_item", "payload": {"type": "message", "role": "user", "id": f"xb-u-{i}", "content": [{"type": "input_text", "text": f"Beacon 索引压测第 {i} 轮：检查 P99 分位数与内存占用"}]}})
        codex_beacon_rows.append({"timestamp": tu + 12_000, "type": "response_item", "payload": {"type": "message", "role": "assistant", "id": f"xb-a-{i}", "status": "completed", "content": [{"type": "output_text", "text": f"第 {i} 轮复测完成：按整轮原始样本重新计算 P99 = {48 - i * 3}ms，未修改任何生产配置。"}]}})
    codex_beacon_rows.append({"timestamp": t0 + 300_000, "type": "token_usage_record", "payload": {"response_id": "xb-r1", "model": "gpt-5.2-codex", "usage": {"input_tokens": 2200, "cached_input_tokens": 1200, "cache_write_input_tokens": 0, "output_tokens": 540, "reasoning_output_tokens": 0, "total_tokens": 2740}}})
    codex_beacon_rows.append({"timestamp": t0 + 301_000, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "xb-t5", "last_agent_message": "第 5 轮复测完成"}})
    _write_jsonl(codex_beacon_path, codex_beacon_rows)

    # ── 5. Claude / Cedar：0 条消息空记录，今日新开在线只读 ──
    _write_claude_reg(claude_dir, 20003, "60003", SID_CLAUDE_CEDAR, "/workspace/Cedar", "idle", t0 + 11 * 60_000)

    procs = [
        ProcInfo(pid=20001, ppid=100, state="S", proc_start="60001", tty="/dev/pts/20", cwd="/workspace/Atlas", cmdline="claude", argv=["claude"]),
        ProcInfo(pid=20011, ppid=101, state="S", proc_start="60011", tty="/dev/pts/21", cwd="/workspace/Atlas", cmdline="/usr/bin/codex", argv=["/usr/bin/codex"], open_fds=[str(codex_dir / "thread-writer-locks" / f"{SID_CODEX_ATLAS}.lock")]),
        ProcInfo(pid=20002, ppid=102, state="S", proc_start="60002", tty="/dev/pts/81", cwd="/workspace/Beacon", cmdline="claude", argv=["claude"]),
        ProcInfo(pid=20012, ppid=103, state="S", proc_start="60012", tty="/dev/pts/22", cwd="/workspace/Beacon", cmdline="/usr/bin/codex", argv=["/usr/bin/codex"], open_fds=[str(codex_dir / "thread-writer-locks" / f"{SID_CODEX_BEACON}.lock")]),
        ProcInfo(pid=20003, ppid=104, state="S", proc_start="60003", tty="/dev/pts/82", cwd="/workspace/Cedar", cmdline="claude", argv=["claude"]),
    ]
    panes = [
        TmuxPaneInfo("cc-atlas-1", "0", "%20", "/dev/pts/20", 20001, "claude", "/workspace/Atlas"),
        TmuxPaneInfo("cx-atlas-1", "0", "%21", "/dev/pts/21", 20011, "codex", "/workspace/Atlas"),
        TmuxPaneInfo("cx-beacon-1", "0", "%22", "/dev/pts/22", 20012, "codex", "/workspace/Beacon"),
    ]
    tmux = StaticTmux(cfg.tmux_socket, panes)
    svc = CCDashService(cfg, proc_scanner=lambda: list(procs), tmux_controller=tmux)

    svc.refresh(full_history=True)
    # 预先将 Codex/Beacon 标为已读；Claude/Atlas 已读至第 9 轮（第 10、11 轮保持未读）；Codex/Atlas 和 Claude/Beacon 未读
    s_xb = svc.get_session("codex", SID_CODEX_BEACON)
    if s_xb and s_xb.latest_completed_msg_id:
        svc.read_state_mgr.mark_read_up_to(
            "codex",
            SID_CODEX_BEACON,
            message_id=s_xb.latest_completed_msg_id,
            timestamp_ms=s_xb.latest_completed_msg_ts_ms,
            ordinal=s_xb.latest_completed_msg_ordinal,
            source="qa:init",
        )
    # Claude/Atlas 标为已读到第 9 轮（atlas-a-09），这样第 10、11 轮未读
    msgs_ca, _ = svc.get_messages("claude", SID_CLAUDE_ATLAS, limit=200)
    m9 = next((m for m in msgs_ca if m.message_id == "atlas-a-09"), None)
    if m9:
        svc.read_state_mgr.mark_read_up_to(
            "claude",
            SID_CLAUDE_ATLAS,
            message_id=m9.message_id,
            timestamp_ms=m9.timestamp_ms,
            ordinal=m9.ordinal,
            source="qa:init",
        )
    svc.refresh(full_history=True)

    paths = {
        f"claude:{SID_CLAUDE_ATLAS}": claude_atlas_path,
        f"codex:{SID_CODEX_ATLAS}": codex_atlas_path,
        f"claude:{SID_CLAUDE_BEACON}": claude_beacon_path,
        f"codex:{SID_CODEX_BEACON}": codex_beacon_path,
    }
    return cfg, svc, paths
