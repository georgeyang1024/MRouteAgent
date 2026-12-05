"""文件说明：模型导入的 dsh（DeepSeek Harness）解析器，读 ``~/.dsh/profiles/*/cordis.patch.yml``（ADR 0072）。
每个 profile 的 cordis.patch.yml 是插件条目的列表，模型在 ``id: llm-pi-ai`` 那一条的 ``config.providers.<id>``
下：``displayName``、``api``（取值和 pi 相同）、``baseURL``、``apiKeyEnv``、``defaultInput`` 和 ``models[]``
（``id``、``name``、``contextWindow``、``maxTokens``、``input``）。密钥只写了变量名，值在
``~/.dsh/.credentials.yaml`` 的 ``refs`` 里。同一主目录里的各个 profile 合成一项：同一供应商 id 的模型取并集，
字段冲突时按 PROFILE_ORDER 的顺序先出现的为准。``lip`` 插件的 modelGateway 与 llm-pi-ai 里的 lip 供应商相同，
dsh 内置的 DeepSeek 官方模型不在人的配置里，两者都不导入。
时间：2026-11-24
"""

from __future__ import annotations

from pathlib import Path

from ..common import AgentConfig, Key, ModelEntry, ProviderEntry, ReadContext, as_int, dedupe, env_key, label_for
from .pi import api_format

ID = "dsh"  # --agent 用的名字
NAME = "dsh"  # 给人看的名字

PLUGIN_ID = "llm-pi-ai"  # 存供应商和模型的插件条目
PROFILE_ORDER = ("desktop", "dsh-tui", "web")  # 合并时优先的 profile，其余按名字排在后面


def _yaml():
    """按需导入 PyYAML：缺了它只让 dsh 这一项读取失败，不影响其它 agent。"""
    import yaml
    return yaml


def profile_files(root: Path) -> list[Path]:
    """各 profile 的 cordis.patch.yml，按 PROFILE_ORDER 再按名字排序。"""
    files = [p for p in (root / "profiles").glob("*/cordis.patch.yml") if p.is_file()]

    def rank(p: Path) -> tuple[int, str]:
        """排序键：优先的 profile 在前，其余按名字。"""
        name = p.parent.name
        return (PROFILE_ORDER.index(name) if name in PROFILE_ORDER else len(PROFILE_ORDER), name.lower())

    return sorted(files, key=rank)


def credential_refs(root: Path) -> dict[str, str]:
    """``.credentials.yaml`` 里 ``refs`` 的变量名到值；文件不在或读不了时为空。"""
    try:
        data = _yaml().safe_load((root / ".credentials.yaml").read_text(encoding="utf-8-sig")) or {}
    except Exception:  # noqa: BLE001 - 文件不在、YAML 坏了或缺 PyYAML：当没有，密钥照样按变量名记
        return {}
    refs = data.get("refs") if isinstance(data, dict) else None
    return {str(k): v for k, v in (refs or {}).items() if isinstance(v, str)} if isinstance(refs, dict) else {}


def llm_providers(data: object) -> dict | None:
    """一个 profile 的条目列表里 llm-pi-ai 那一条的 providers；没有这一条时返回 None。"""
    if not isinstance(data, list):
        return None
    for entry in data:
        if isinstance(entry, dict) and (entry.get("id") == PLUGIN_ID or
                                        str(entry.get("name") or "").endswith("/dsh-" + PLUGIN_ID)):
            config = entry.get("config") if isinstance(entry.get("config"), dict) else {}
            providers = config.get("providers")
            return providers if isinstance(providers, dict) else {}
    return None


def read(home: Path, ctx: ReadContext) -> AgentConfig | None:
    """读一个主目录里 dsh 各 profile 的模型配置并合成一项；没有 ~/.dsh/profiles 时返回 None。"""
    root = home / ".dsh"
    if not (root / "profiles").is_dir():
        return None
    yaml = _yaml()
    refs = credential_refs(root)
    merged: dict[str, dict] = {}  # 供应商 id -> 先出现的配置
    models: dict[str, list[ModelEntry]] = {}  # 供应商 id -> 各 profile 里的模型（未去重）
    files: list[str] = []
    problems: list[str] = []
    for path in profile_files(root):
        try:
            providers = llm_providers(yaml.safe_load(path.read_text(encoding="utf-8-sig")))
        except Exception as e:  # noqa: BLE001 - 一个 profile 坏了只跳过它，别的照读
            problems.append(f"read_error:{path.parent.name}: {type(e).__name__}: {e}")
            continue
        if providers is None:  # 这个 profile 没有配模型（插件自己的目录也在 profiles 下）
            continue
        files.append(str(path))
        for pid, conf in providers.items():
            if not isinstance(conf, dict):
                continue
            merged.setdefault(str(pid), conf)
            default_input = conf.get("defaultInput")
            for m in conf.get("models") or []:
                if not isinstance(m, dict) or not m.get("id"):
                    continue
                model = str(m["id"]).strip()
                inputs = m.get("input") if isinstance(m.get("input"), list) else default_input
                models.setdefault(str(pid), []).append(ModelEntry(
                    model=model, label=label_for(m.get("name"), model),
                    context_window=as_int(m.get("contextWindow")), max_output_tokens=as_int(m.get("maxTokens")),
                    vision=("image" in inputs) if isinstance(inputs, list) else None,
                ))
    if not files:
        return AgentConfig(files=[], providers=[], problems=problems or ["no_models"])

    out: list[ProviderEntry] = []
    for pid, conf in merged.items():
        if not models.get(pid):
            continue
        if str(conf.get("apiKey") or "").strip():
            key = Key(value=str(conf["apiKey"]).strip())
        elif str(conf.get("apiKeyEnv") or "").strip():
            key = env_key(str(conf["apiKeyEnv"]).strip(), ctx, refs)
        else:
            key = Key()
        out.append(ProviderEntry(
            name=str(conf.get("displayName") or pid), base_url=str(conf.get("baseURL") or "").strip(),
            api_format=api_format(str(conf.get("api") or "")), key=key, models=dedupe(models[pid]),
        ))
    return AgentConfig(files=files, providers=out, problems=problems)
