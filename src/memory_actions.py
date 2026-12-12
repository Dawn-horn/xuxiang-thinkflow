"""User-only memory operations. None are registered as model tools."""
from __future__ import annotations

import asyncio
from . import memory_archive
from .memory_sediment import remember


def cache_report(agent):
    """Compare observed traffic without sending probes or treating missing counts as misses."""
    if not agent.memory.config.active or not agent.memory.config.cache_compare:
        raise ValueError("请先启用缓存对照。")
    groups = {}
    for turn in agent.usage.turns:
        group = turn.cache_group
        if not group:
            continue
        key = group["provider"], group["model"], group["layout"]
        row = groups.setdefault(key, dict(**group, turns=0, observed=0, input_tokens=0, hits=0, ratio=None))
        row["turns"] += 1
        if turn.input_complete and turn.cache_read_reported and 0 <= turn.cached_tokens <= turn.prompt_tokens:
            row["observed"] += 1
            row["input_tokens"] += turn.prompt_tokens
            row["hits"] += turn.cached_tokens
            if row["input_tokens"]:
                row["ratio"] = row["hits"] / row["input_tokens"]
    comparisons = []
    for (provider, model, layout), row in groups.items():
        if layout != "prefix" or row["ratio"] is None:
            continue
        other = groups.get((provider, model, "tail"))
        if other and other["ratio"] is not None:
            diff = (row["ratio"] - other["ratio"]) * 100
            comparisons.append(f"{model}（{provider}）前置相对尾部 {diff:+.1f} 个百分点")
    hint = ("。".join(comparisons) + "。来自不同任务，仅作观察，不自动切换。" if comparisons else
            "同一会话、端点与模型需要两种布局均有实报数据。切换后继续正常工作即可。")
    return {"rows": list(groups.values()), "recommendation": hint}


def user_action(agent, method, params):
    store = agent.memory
    if not store.config.active:
        raise ValueError("记忆已关闭或处于临时模式。")
    session = agent.memory_session_id
    if method == "memory_fact":
        kind = params.get("kind")
        if kind not in ("fact", "preference"):
            raise ValueError("请选择事实或偏好。")
        return {"ref": remember(store, session, "manual", 0, kind, params.get("text"), "user")}
    if method == "memory_cache":
        return cache_report(agent)
    if method == "memory_backup":
        return memory_archive.backup(store, params.get("filename"))
    if method == "memory_restore":
        return memory_archive.restore(store, params.get("filename"))
    if method in ("memory_share", "memory_share_preview"):
        ref, revision = params.get("ref"), params.get("revision")
        preview = memory_archive.share_preview(store, ref, revision)
        if method == "memory_share_preview":
            return {"text": preview}
        if params.get("text") != preview:
            raise ValueError("预览已变化，请重新确认。")
        return {"ref": memory_archive.share(store, session, ref, params.get("target_cwd"), revision)}
    raise ValueError("无效的记忆操作。")


async def dispatch_memory(service, method, params):
    session = params.get("session_id")
    service._require_input_target(session, archived_allowed=True)
    if method == "memory_access":
        store = service.agent.memory
        if set(params) != {"session_id"}:
            service._require_idle()
            previous = store.access()
            store.set_access({k: v for k, v in params.items() if k != "session_id"})
            try:
                service._save()
            except Exception:
                store.set_access(previous)
                raise
        return store.access()
    if method == "memory_cache":
        return service._clean(cache_report(service.agent))
    service._require_idle()
    service._workspace_mutating = True
    try:
        return service._clean(await asyncio.to_thread(user_action, service.agent, method, params))
    finally:
        service._workspace_mutating = False
