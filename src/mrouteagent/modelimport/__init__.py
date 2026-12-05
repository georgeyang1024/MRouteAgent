"""文件说明：模型导入——从外部 agent 的配置导入供应商和模型（ADR 0072）。
``scan()`` 在要读的主目录里找外部 agent、探测它们的每个供应商，把每个模型标为可导入、已存在、
暂不支持或探测失败。``apply()`` 写入一个 agent 里勾选的模型：地址和密钥相同的供应商复用，已有的
模型跳过，什么都不覆盖。``view()`` 把扫描结果转成面板和 ``--list`` 用的样子，密钥打码。
命令行和面板接口都只走这三个函数。
时间：2026-11-24
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlsplit

from . import store
from .. import prices
from .agents import AGENTS
from .common import AgentConfig, ModelEntry, ProviderEntry, ReadContext, as_int, process_env
from .homes import LOCAL, Home, import_homes
from .probe import FAILED, OK, UNSUPPORTED, Outcome, probe_all

EXISTS = "exists"  # 模型状态「已存在」：库里同一供应商下已有同一模型 ID
STATUSES = (OK, EXISTS, UNSUPPORTED, FAILED)  # 模型的四种状态


class ImportInputError(ValueError):
    """请求里点名的 agent 或模型不在这次扫描结果里。"""


@dataclass
class FoundModel:
    """扫描结果里的一个模型。"""
    pick: str  # "<供应商序号>:<模型 ID>"，导入请求用它点名
    entry: ModelEntry  # 配置里的字段，缺的用探测到的列表补上
    status: str  # STATUSES 之一


@dataclass
class FoundProvider:
    """扫描结果里的一个供应商。"""
    index: int  # 在这个 agent 的供应商里的序号
    entry: ProviderEntry  # 配置里的样子
    outcome: Outcome  # 探测结果
    name: str  # 新建时用的名字（还没处理和已有供应商重名）
    existing: dict | None  # 匹配上的已有供应商行；没有为 None
    models: list[FoundModel] = field(default_factory=list)  # 它下面的模型

    @property
    def base_url(self) -> str:
        """写库用的地址：探测通过的那个，否则是配置里的。"""
        return self.outcome.base_url or self.entry.base_url


@dataclass
class FoundAgent:
    """扫描结果里的一个外部 agent（某个主目录里的一份配置）。"""
    key: str  # "<id>@<主目录>"，导入请求用它点名
    agent: str  # agent 的 ID，如 "pi"
    name: str  # agent 给人看的名字
    home: Home  # 所在主目录
    files: list[str]  # 读过的配置文件
    problems: list[dict]  # 读取问题，每条 {"code", "detail"}
    providers: list[FoundProvider]  # 它的供应商

    def count(self, status: str) -> int:
        """处于某种状态的模型个数。"""
        return sum(1 for p in self.providers for m in p.models if m.status == status)


@dataclass
class ScanResult:
    """一次扫描的结果；面板接口在内存里保留它一段时间，导入时按 id 取回。"""
    id: str  # 扫描 id
    created: float  # 扫描完成的时间（epoch 秒）
    agents: list[FoundAgent]  # 找到的外部 agent
    not_scanned: list[str]  # 因为没在运行而没扫描的 WSL 发行版


def discover(homes: list[Home]) -> list[tuple[Home, object, AgentConfig]]:
    """读出每个主目录里的每个 agent 配置；读不了的记为该 agent 的问题，不让整个扫描失败。"""
    found = []
    for home in homes:
        ctx = ReadContext(local=home.kind == LOCAL, getenv=process_env)
        for agent in AGENTS.values():
            try:
                config = agent.read(home.path, ctx)
            except Exception as e:  # noqa: BLE001 - 别的程序的文件，什么状态都可能有
                config = AgentConfig(files=[], providers=[],
                                     problems=[f"read_error:{type(e).__name__}: {e}"])
            if config is not None:
                found.append((home, agent, config))
    return found


def _provider_name(entry: ProviderEntry, agent_name: str, nameless: int) -> str:
    """新供应商的名字：配置里的名字，没有就用 agent 名。"""
    if entry.name:
        return entry.name
    if nameless > 1:  # 同一个 agent 有几个没名字的供应商：用主机名区分
        host = urlsplit(entry.base_url).hostname or ""
        return f"{agent_name} · {host}" if host else agent_name
    return agent_name


def _complete(m: ModelEntry, meta: dict | None) -> ModelEntry:
    """用探测到的列表补上配置里没写的上下文、最大输出和视觉。"""
    meta = meta or {}
    return ModelEntry(
        model=m.model, label=m.label,
        context_window=m.context_window or as_int(meta.get("context_window")),
        max_output_tokens=m.max_output_tokens or as_int(meta.get("max_output_tokens")),
        vision=m.vision if m.vision is not None else meta.get("vision"),
    )


def _problem(text: str) -> dict:
    """把 "代码:详情" 拆成 {"code", "detail"}。"""
    code, _, detail = text.partition(":")
    return {"code": code, "detail": detail.strip()}


def evaluate(db, home: Home, agent, config: AgentConfig, outcomes: list[Outcome]) -> FoundAgent:
    """结合探测结果和当前的库，算出一个 agent 下每个供应商、每个模型的状态。"""
    nameless = sum(1 for p in config.providers if not p.name)
    providers: list[FoundProvider] = []
    for i, (entry, outcome) in enumerate(zip(config.providers, outcomes)):
        found = FoundProvider(index=i, entry=entry, outcome=outcome,
                              name=_provider_name(entry, agent.NAME, nameless), existing=None)
        found.existing = store.find_provider(db, found.base_url, entry.key)
        have = store.existing_models(db, found.existing["id"]) if found.existing else set()
        for m in entry.models:
            status = EXISTS if m.model in have else outcome.status
            found.models.append(FoundModel(pick=f"{i}:{m.model}", entry=_complete(m, outcome.meta.get(m.model)),
                                           status=status))
        providers.append(found)
    return FoundAgent(key=f"{agent.ID}@{home.shown}", agent=agent.ID, name=agent.NAME, home=home,
                      files=config.files, problems=[_problem(p) for p in config.problems], providers=providers)


async def scan(db, homes: list[Home] | None = None, not_scanned: list[str] | None = None,
               timeout: float = 8.0) -> ScanResult:
    """查找、读取并探测。

    读文件放在线程里做：从 WSL 看 Windows 盘、从 Windows 看 WSL 主目录都很慢，不能卡住事件循环。"""
    if homes is None:
        homes, not_scanned = await asyncio.to_thread(import_homes)
    found = await asyncio.to_thread(discover, homes)
    flat = [p for _, _, config in found for p in config.providers]
    outcomes = await probe_all(flat, timeout=timeout)
    agents: list[FoundAgent] = []
    at = 0
    for home, agent, config in found:
        n = len(config.providers)
        agents.append(evaluate(db, home, agent, config, outcomes[at:at + n]))
        at += n
    return ScanResult(id=uuid.uuid4().hex, created=time.time(), agents=agents, not_scanned=list(not_scanned or []))


def find_agent(result: ScanResult, name: str) -> list[FoundAgent]:
    """名字对应的 agent：先按 key 精确匹配，否则返回各主目录里同一 ID 的全部。"""
    exact = [a for a in result.agents if a.key == name]
    return exact or [a for a in result.agents if a.agent == name]


def apply(db, result: ScanResult, agent_key: str, picks: list[str], include_failed: bool = False) -> dict:
    """导入一个 agent 里勾选的模型。

    这里会再判断一次「已存在」：扫描之后库可能变了。探测失败的模型只在 include_failed 时导入，
    暂不支持和已存在的从不导入。"""
    agent = next((a for a in result.agents if a.key == agent_key), None)
    if agent is None:
        raise ImportInputError(f"no such agent in this scan: {agent_key}")
    known = {m.pick for p in agent.providers for m in p.models}
    unknown = [p for p in picks if p not in known]
    if unknown:
        raise ImportInputError(f"no such model in this scan: {', '.join(unknown)}")
    wanted = set(picks)
    created: list[str] = []
    reused: list[str] = []
    imported: list[dict] = []
    skipped: list[dict] = []
    for prov in agent.providers:
        usable: list[FoundModel] = []
        for m in prov.models:
            if m.pick not in wanted:
                continue
            if m.status == OK or (m.status == FAILED and include_failed):
                usable.append(m)
            else:
                skipped.append({"model": m.entry.model, "provider": prov.name, "reason": m.status})
        if not usable:
            continue
        row = store.find_provider(db, prov.base_url, prov.entry.key)
        if row:
            pid, name = row["id"], row["name"]
            if name not in reused:
                reused.append(name)
        else:
            name = store.free_name(db, prov.name, agent.name)
            pid = store.create_provider(db, name, prov.base_url, prov.entry.key)
            created.append(name)
        have = store.existing_models(db, pid)
        for m in usable:
            if m.entry.model in have:
                skipped.append({"model": m.entry.model, "provider": name, "reason": EXISTS})
                continue
            prices.apply_guess(db, store.create_model(db, pid, m.entry))  # default price (ADR 0105)
            have.add(m.entry.model)
            imported.append({"model": m.entry.model, "provider": name})
    return {"providers_created": created, "providers_reused": reused,
            "models_imported": imported, "models_skipped": skipped}


def _simple_mask(secret: str) -> str:
    """没传打码函数时用的简单打码（CLI 和测试用；面板接口传 api.mask）。"""
    return (secret[:3] + "•" * 8 + secret[-4:]) if len(secret) >= 16 else ("•" * 8 if secret else "")


def view(result: ScanResult, mask: Callable[[str], str] = _simple_mask) -> dict:
    """扫描结果转成面板用的 JSON，密钥打码。"""
    agents = []
    for a in result.agents:
        providers = []
        for p in a.providers:
            providers.append({
                "index": p.index, "name": p.name, "base_url": p.base_url, "format": p.entry.api_format,
                "inferred": p.outcome.inferred, "status": p.outcome.status,
                "reason": p.outcome.reason, "detail": p.outcome.detail,
                "key": mask(p.entry.key.value), "key_env": "" if p.entry.key.value else p.entry.key.env,
                "existing": {"id": p.existing["id"], "name": p.existing["name"]} if p.existing else None,
                "models": [{
                    "pick": m.pick, "model": m.entry.model, "label": m.entry.label,
                    "context_window": m.entry.context_window, "max_output_tokens": m.entry.max_output_tokens,
                    "vision": bool(m.entry.vision), "status": m.status,
                } for m in p.models],
            })
        agents.append({
            "key": a.key, "agent": a.agent, "name": a.name, "home": a.home.shown, "home_kind": a.home.kind,
            "distro": a.home.distro, "files": a.files, "problems": a.problems,
            "counts": {s: a.count(s) for s in STATUSES}, "providers": providers,
        })
    return {"scan_id": result.id, "agents": agents, "not_scanned": result.not_scanned}
