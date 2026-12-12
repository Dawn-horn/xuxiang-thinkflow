"""Optional compact notes emitted by the current generation through the normal tool path."""
from __future__ import annotations

import json
from .memory_history import resolve_work
from .memory_review import split_revision
from .memory_sediment import get_facts, remember


def kinds(config):
    if not config.active:
        return []
    return (["fact", "preference"] if config.facts else []) + (["summary"] if config.semantic else [])


def schema(config):
    props = {
        "kind": {"type": "string", "enum": kinds(config)},
        "text": {"type": "string", "minLength": 1, "maxLength": 500},
    }
    if config.facts:
        props["replace"] = {"type": "string", "description": "用户明确更正时，填写已注入的同类事实引用"}
    if config.semantic:
        props.update({key: {"type": "string"} for key in ("why", "avoid", "next", "evidence")})
    return {"type": "object", "properties": props, "required": ["kind", "text"], "additionalProperties": False}


def guidance(config):
    parts = ['<tf-remember id="编号">{"kind":"类型","text":"内容"}</tf-remember>']
    if config.facts:
        parts.append("只摘录当次用户原话中的稳定 fact 或 preference，明确更正时可用 replace 指定原引用。")
    if config.semantic:
        parts.append("复杂任务交付时可写一条 summary，text 存结论，why 原因、avoid 否决方案、next 下一步、evidence 回执如 receipt:1，合计≤500字。")
    return "".join(parts)


def write_note(agent, args):
    store = agent.memory
    kind = args.get("kind")
    if not store.contribute or kind not in kinds(store.config) or not agent.conversation.requests:
        raise ValueError("此类记忆未开放或没有当前用户输入。")
    if agent.executor.security.read_only:
        raise ValueError("只读模式下模型不能写入记忆。")
    request = agent.conversation.requests[-1]
    text = args.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 500 or store.redact(text) != text:
        raise ValueError("记忆必须是非敏感的 1–500 字符文本。")
    text = text.strip()
    if kind == "summary":
        if set(args) - {"kind", "text", "why", "avoid", "next", "evidence"}:
            raise ValueError("摘要含未知字段。")
        note = {"text": text}
        for key in ("why", "avoid", "next", "evidence"):
            if key in args:
                value = args[key]
                if not isinstance(value, str) or not value.strip() or store.redact(value) != value:
                    raise ValueError("摘要字段须为非空、非敏感文本。")
                note[key] = value.strip()
        if "evidence" in note:
            record = next((r for r in agent.context.records if r.evidence_ref == note["evidence"]), None)
            if not record or record.tool == "remember" or record.status not in ("success", "failed", "conflict"):
                raise ValueError("找不到有效的证据回执。")
            note["status"] = record.status
        text = json.dumps(note, ensure_ascii=False, separators=(",", ":"))
        if len(text) > 500:
            raise ValueError("结构化摘要连同字段名须在 500 字符以内。")
        if not agent._run_active:
            raise ValueError("摘要只能关联当前执行中的请求。")
        agent._pending_summary = (request["ref"], agent.events.turn, text)
        return "已暂存，任务成功交付后写入摘要。"
    else:
        if store.scheduled:
            raise ValueError("定时任务不能代替用户提供个人偏好或长期事实。")
        if set(args) - {"kind", "text", "replace"} or text not in request["text"]:
            raise ValueError("长期事实或偏好必须逐字取自当前用户消息。")
        if "replace" in args:
            old = args["replace"]
            if not store.use or not agent.usage.turns or old not in agent.usage.turns[-1].memory_refs:
                raise ValueError("只可更新本轮已提供的项目事实。")
            entry, review = resolve_work(store, old)
            if (entry.get("kind") != kind or review.archived or review.active_ref(entry["ref"]) != old
                    or entry.get("source") == "user" or any(not e[1].startswith("model-") for e in review.events)):
                raise ValueError("来源已变化或由用户管理，请在记忆面板核对。")
            base, _ = split_revision(old)
            changed = store.update("model-" + agent.memory_session_id, base, review.revision, "correct", text)
            return changed.active_ref(base)
        for entry in get_facts(store.cwd, store.config) if store.use else ():
            if entry.get("kind") == kind and entry["text"] == text:
                _, review = resolve_work(store, entry["ref"])
                if not review.archived and not review.correction:
                    return entry["ref"]
    return remember(store, agent.memory_session_id, request["ref"], agent.events.turn, kind, text)


def commit_summary(agent):
    pending = agent._pending_summary
    if not pending or pending[0] != agent.conversation.current_ref:
        return
    source, turn, text = pending
    try:
        ref = remember(agent.memory, agent.memory_session_id, source, turn, "summary", text)
    except (OSError, ValueError) as exc:
        agent.view.render_info(f"本次摘要未保存：{exc}")
    else:
        agent.conversation.requests[-1]["memory_summary"] = ref
