"""文件说明：模型导入读取的外部 agent 注册表，每个 agent 一个模块（ADR 0072）。
模块提供 ``ID``（``--agent`` 用的名字）、``NAME``（给人看的名字）和 ``read(home, ctx)``：返回该
agent 在这个主目录里的配置，没有配置时返回 None。加一个 agent 就是在这里加一个模块。
时间：2026-11-24
"""

from __future__ import annotations

from . import claude_code, codex, dsh, magpie, opencode, pi, qwen_code

# 按这个顺序扫描和展示。
AGENTS = {m.ID: m for m in (pi, codex, claude_code, qwen_code, opencode, dsh, magpie)}
