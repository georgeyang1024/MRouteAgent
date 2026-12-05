"""文件说明：``mrouteagent import model`` 命令，在终端里做模型导入（ADR 0072）。
和 ``mrouteagent token`` 一样直接写数据库：不要求服务在跑，也不要令牌；运行中的服务每次都从库里读
模型表，所以写进去马上生效。输出沿用其它命令的英文。
时间：2026-11-24
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from . import EXISTS, FAILED, OK, UNSUPPORTED, FoundAgent, ImportInputError, ScanResult, apply, find_agent, scan

# 探测原因代码到英文说明的对应。
REASONS = {
    "key_command": "the key comes from a command, which is not run",
    "key_invalid": "the key in the config is not a usable key (a placeholder?)",
    "no_address": "the config has no address for it",
    "network": "cannot connect",
    "http": "error answer",
    "not_a_list": "answered, but not with an OpenAI model list",
    "format": "declares another API format and has no OpenAI model list",
}
# 模型状态在列表里的标记。
MARKS = {OK: "ok", EXISTS: "exists", UNSUPPORTED: "unsupported", FAILED: "failed"}
# agent 读取问题代码到英文说明的对应。
PROBLEMS = {"no_models": "no models configured", "read_error": "the config could not be read"}


def reason_text(p) -> str:
    """供应商探测失败或不支持的原因，转成一句英文。"""
    text = REASONS.get(p.outcome.reason, p.outcome.reason)
    return f"{text} ({p.outcome.detail})" if p.outcome.detail else text


def where(a: FoundAgent) -> str:
    """agent 所在的主目录，标明是 Windows 还是 WSL 一侧。"""
    if a.home.kind == "wsl":
        return f"WSL {a.home.distro}: {a.home.shown}"
    if a.home.kind == "windows":
        return f"Windows: {a.home.shown}"
    return a.home.shown


def print_agent(a: FoundAgent, numbered: bool) -> list:
    """打印 agent 的供应商和模型，按打印顺序返回模型，用来把输入的编号对回模型。"""
    order = []
    print(f"{a.name}  [{a.key}]  {where(a)}")
    for prob in a.problems:
        print(f"  ! {PROBLEMS.get(prob['code'], prob['code'])} {prob['detail']}".rstrip())
    for p in a.providers:
        notes = []
        if p.existing:
            notes.append(f"same as provider \"{p.existing['name']}\"")
        if p.outcome.inferred:
            notes.append(f"declares {p.entry.api_format}; OpenAI format inferred by the probe, test after import")
        if not p.entry.key.value and p.entry.key.env:
            notes.append(f"key from ${p.entry.key.env}: the service has to see this variable")
        if p.outcome.status != OK:
            notes.append(reason_text(p))
        print(f"  provider {p.name}  {p.base_url or '-'}  ({'; '.join(notes) or 'OpenAI Chat'})")
        for m in p.models:
            order.append(m)
            num = f"{len(order):>3}. " if numbered else "  - "
            extra = [f"context {m.entry.context_window or 'default'}"]
            if m.entry.vision:
                extra.append("images")
            if m.entry.label:
                extra.append(m.entry.label)
            print(f"    {num}[{MARKS[m.status]:<11}] {m.entry.model}  ({', '.join(extra)})")
    return order


def parse_numbers(text: str, n: int) -> list[int] | None:
    """把 ``1,3-5`` 解析成从 0 开始的下标；格式不对或越界时返回 None。"""
    out: list[int] = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        lo, _, hi = part.partition("-")
        if not lo.isdigit() or (hi and not hi.isdigit()):
            return None
        a, b = int(lo), int(hi or lo)
        if not 1 <= a <= b <= n:
            return None
        out += range(a - 1, b)
    return out


def ask(prompt: str) -> str:
    """读一行输入；输入流结束时当作空。"""
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def report(out: dict) -> None:
    """打印导入结果。"""
    for name in out["providers_created"]:
        print(f"  new provider: {name}")
    for name in out["providers_reused"]:
        print(f"  existing provider used: {name}")
    for m in out["models_imported"]:
        print(f"  imported: {m['model']}  ({m['provider']})")
    for m in out["models_skipped"]:
        print(f"  skipped: {m['model']}  ({m['reason']})")
    print(f"{len(out['models_imported'])} models imported, {len(out['providers_created'])} providers created, "
          f"{len(out['models_skipped'])} skipped")


def run_import_model(args, data_dir: Path) -> int:
    """命令入口：扫描后列出或导入，返回退出码。

    输出不是终端、又没给 --agent 时只列出不写入。"""
    from ..db import Database

    db = Database(data_dir / "data.db")
    try:
        print("looking for external agents and probing their providers …", flush=True)
        result: ScanResult = asyncio.run(scan(db))
        if result.not_scanned:
            print(f"  not scanned (WSL distributions not running): {', '.join(result.not_scanned)}")
        if not result.agents:
            print("no external agent with a model config was found")
            return 1
        interactive = sys.stdin.isatty() and sys.stdout.isatty() and not args.yes
        if args.list or (not args.agent and not interactive):
            for a in result.agents:
                print()
                print_agent(a, numbered=False)
            return 0
        return pick_and_import(db, result, args, interactive)
    finally:
        db.close()


def pick_and_import(db, result: ScanResult, args, interactive: bool) -> int:
    """选定 agent 和模型后导入：参数点名的直接用，否则在终端里问。"""
    if args.agent:
        matches = find_agent(result, args.agent)
        if not matches:
            print(f"no agent \"{args.agent}\" found; found: {', '.join(a.key for a in result.agents)}")
            return 2
        if len(matches) > 1:
            print(f"\"{args.agent}\" is configured in more than one home; name one: "
                  f"{', '.join(a.key for a in matches)}")
            return 2
        agent = matches[0]
    else:
        print()
        for i, a in enumerate(result.agents, 1):
            print(f"{i:>3}. {a.name:<12} {where(a)}  ({a.count(OK)} importable, {a.count(EXISTS)} already there, "
                  f"{a.count(UNSUPPORTED)} not supported, {a.count(FAILED)} probe failed)")
        got = parse_numbers(ask("agent number: "), len(result.agents))
        if not got or len(got) != 1:
            print("nothing imported")
            return 1
        agent = result.agents[got[0]]

    print()
    order = print_agent(agent, numbered=interactive and not args.model and not args.all)
    if args.model:
        names = set(args.model)
        chosen = [m for m in order if m.entry.model in names]
        missing = names - {m.entry.model for m in chosen}
        if missing:
            print(f"not in {agent.name}'s config: {', '.join(sorted(missing))}")
            return 2
        include_failed = True  # 用 --model 点名就是有意要它，探测失败也导入
    elif args.all:
        chosen = [m for m in order if m.status == OK or (args.include_failed and m.status == FAILED)]
        include_failed = args.include_failed
    elif interactive:
        default = [m for m in order if m.status == OK]
        text = ask(f"models to import (numbers like 1,3-5; all = the {len(default)} importable ones) [all]: ")
        if text.lower() in ("", "all"):
            chosen = default
        else:
            got = parse_numbers(text, len(order))
            if got is None:
                print("nothing imported")
                return 1
            chosen = [order[i] for i in got]
        include_failed = True  # 按编号选中的探测失败模型也是有意要的
    else:
        print("name the models with --model, or import all of them with --all")
        return 2

    chosen = [m for m in chosen if m.status in (OK, FAILED)]
    if not chosen:
        print("nothing to import")
        return 1
    if any(m.status == FAILED for m in chosen):
        print("warning: some of them failed the probe and may not work")
    if interactive and ask(f"import {len(chosen)} models? [Y/n] ").lower() not in ("", "y", "yes"):
        print("nothing imported")
        return 1
    try:
        out = apply(db, result, agent.key, [m.pick for m in chosen], include_failed=include_failed)
    except ImportInputError as e:
        print(str(e))
        return 2
    report(out)
    return 0
