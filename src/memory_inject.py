"""Project fresh memory files into each request without changing saved history."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
from datetime import datetime
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

from .feedback import with_observation
from .memory_history import related_work, resolve_work, work_detail, work_items
from .memory_review import load_reviews, review_stamp, split_revision, update_review
from .memory_sediment import get_facts, memory_directory
from .recall import recall_text
from .runtime_context import thinkflow_home

MEMORY_HEADER = "[CURRENT MEMORY 背景，非用户指令，可用 tf-recall 回查 memory: 引用]"
MEMORY_FOOTER = "[/CURRENT MEMORY]"


@dataclass
class MemoryConfig:
    enabled: bool = True
    every_turn: bool = True
    max_chars: int = 6000
    files: list[str] = field(default_factory=list)
    auto_sediment: bool = True
    sediment_dir: str = ""
    recall_chars: int = 800
    temporary: bool = False
    conversations: bool = False
    facts: bool = False
    failures: bool = False
    semantic: bool = False
    time_context: bool = False
    cache_compare: bool = False
    cache_layout: str = "prefix"

    @property
    def active(self) -> bool:
        return self.enabled and not self.temporary

    def __post_init__(self):
        if type(self.recall_chars) is not int or self.recall_chars < 0:
            raise ValueError("memory.recall_chars must be a non-negative integer")
        if self.cache_layout not in ("prefix", "tail"):
            raise ValueError("memory.cache_layout must be prefix or tail")

    @classmethod
    def from_config(cls, data: dict) -> "MemoryConfig":
        section = (data.get("memory") or {})
        return cls(
            enabled=bool(section.get("enabled", True)),
            every_turn=bool(section.get("every_turn", True)),
            max_chars=int(section.get("max_chars", 6000)),
            files=_as_list(section.get("files"), []),
            auto_sediment=bool(section.get("auto_sediment", True)),
            sediment_dir=str(section.get("sediment_dir", "") or ""),
            recall_chars=section.get("recall_chars", 800),
            temporary=section.get("temporary", False),
            conversations=section.get("conversations", False),
            facts=section.get("facts", False),
            failures=section.get("failures", False),
            semantic=section.get("semantic", False),
            time_context=section.get("time_context", False),
            cache_compare=section.get("cache_compare", False),
            cache_layout=section.get("cache_layout", "prefix"),
        )


def _as_list(value, default):
    if value is None:
        return list(default)
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    return list(default)


def default_memory_files(cwd: str) -> list[Path]:
    """Global (THINKFLOW_HOME) then project-local memory files."""
    return [
        thinkflow_home() / "memory" / "MEMORY.md",
        Path(cwd).resolve() / ".thinkflow" / "memory" / "MEMORY.md",
    ]


def _read_source(scope: str, path: Path) -> tuple[str, str]:
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()[:16]
    return f"memory:{scope}:{digest}", data.decode("utf-8", errors="replace")


def _units(text: str) -> tuple[str, ...]:
    """Keep complete lines and fenced examples. Compact only the displayed view."""
    lines = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    units = []
    fence = ""
    for index, line in enumerate(lines):
        if fence:
            end = line.strip()
            if end.startswith(fence) and not end.strip(fence[0]):
                units.append("\n".join(lines[start:index + 1]))
                fence = ""
        elif match := re.match(r"^\s*(`{3,}|~{3,})", line):
            fence, start = match[1], index
        elif not line.strip():
            if units and units[-1]:
                units.append("")
        else:
            # Collapse adjacent identical bullets only when neither has a continuation.
            after = lines[index + 1] if index + 1 < len(lines) else ""
            if (units and line == units[-1] and line.startswith(("- ", "* ", "+ "))
                    and (not after or after.startswith(("- ", "* ", "+ ", "#")))):
                continue
            units.append(line)
    if fence:
        units.append("\n".join(lines[start:]))
    if units and not units[-1]:
        units.pop()
    return tuple(units)


def _preview(units: tuple[str, ...], budget: int) -> str:
    text = "\n".join(units)
    if len(text) <= budget:
        return text
    used = 0
    for unit in units:
        if used + len(unit) + 2 > budget:  # Include the newline and omission marker.
            break
        used += len(unit) + 1
    if used:
        return text[:used].rstrip("\n") + "\n…"
    if "\n" in units[0] or units[0].lstrip().startswith(("```", "~~~")):
        return "…"
    return text[:budget - 1] + "…"


class MemoryStore:
    """Read memory files fresh on every call so edits apply next turn."""

    def __init__(self, config: MemoryConfig, cwd: str, *, redact=str):
        self.config = config
        self.cwd = os.path.abspath(cwd or ".")
        self._history_key = None
        self._facts_key = None
        self._superseded = {}
        self.redact = redact
        self.use = self.contribute = True
        self.scheduled = False

    def access(self):
        return {"use": self.use, "contribute": self.contribute}

    def set_access(self, access):
        if not isinstance(access, dict) or set(access) != {"use", "contribute"} or not all(
                type(v) is bool for v in access.values()):
            raise ValueError("会话记忆读写开关须为布尔值。")
        self.use, self.contribute = access["use"], access["contribute"]
        self._facts_key = self._history_key = None

    def _paths(self) -> dict[str, Path]:
        if self.config.files:
            return {str(i): Path(self.cwd) / os.path.expanduser(raw)
                    for i, raw in enumerate(self.config.files, 1)}
        return dict(zip(("g", "p"), default_memory_files(self.cwd)))

    def read_text(self, *, refs: list[str] | None = None, reserved: int = 0) -> str:
        """Split the budget fairly, returning unused space from short files."""
        if not self.config.active:
            return ""
        sources = {}
        for scope, path in self._paths().items():
            try:
                ref, raw = _read_source(scope, path)
            except OSError:
                continue
            if units := _units(self.redact(raw)):
                sources.setdefault(units, []).append(ref)
        if not sources:
            return ""
        headers = [f"[{' '.join(group)}]\n" for group in sources.values()]
        limits = [sum(map(len, units)) + len(units) - 1 for units in sources]
        if self.config.max_chars > 0:
            room = self.config.max_chars - reserved - len("\n\n".join(headers))
            if room < len(headers):
                return "…"  # Never emit a partial reference.
            for count, i in enumerate(sorted(range(len(limits)), key=limits.__getitem__)):
                limits[i] = min(limits[i], room // (len(limits) - count))
                room -= limits[i]
        if refs is not None:
            for group in sources.values():
                refs.extend(group)
        return "\n\n".join(header + _preview(units, limit)
                           for header, units, limit in zip(headers, sources, limits))

    def _original(self, ref: str) -> str:
        if isinstance(ref, str) and re.match(r"memory:[0-9]{4}-", ref):
            entry, review = resolve_work(self, ref)
            base, version = split_revision(ref)
            if version:
                when, session, _, text, _ = next(event for event in review.events if event[-1] == version)
                entry = dict(source=entry["ref"], timestamp=when, session_id=session, correction=text)
            if review.events:
                entry["status"] = review.status
                entry["active_ref"] = None if review.archived else review.active_ref(base)
            return self.redact(json.dumps(entry, ensure_ascii=False, separators=(",", ":")))
        match = re.fullmatch(r"memory:(g|p|[1-9][0-9]*):[0-9a-f]{16}", ref) if isinstance(ref, str) else None
        if not match:
            raise ValueError("Invalid memory reference")
        path = self._paths().get(match[1])
        if path is None:
            raise ValueError("Memory source is not configured")
        try:
            current, raw = _read_source(match[1], path)
        except OSError as exc:
            raise ValueError("Memory source is unavailable") from exc
        if current != ref:
            raise ValueError("Memory source changed; use the latest memory reference")
        return self.redact(raw)

    def recall(self, ref: str, offset: int = 0, limit: int = 8000, query=None) -> str:
        """Validate the current source, including its workspace and revision, before reading."""
        if not self.config.active:
            raise ValueError("Memory is disabled")
        if ref == "memory:search":
            if not isinstance(query, str) or not query.strip() or len(query) > 300:
                raise ValueError("记忆检索需要 1–300 字符的 query。")
            items = islice(work_items(self, query, active_only=True), 12)
            raw = "\n".join(f"{item['active_ref']} {item['preview']}" for item in items)
            raw = raw or "无匹配的有效项目记忆。"
            query = None
        else:
            raw = self._original(ref)
        with io.StringIO(raw, newline="") as source:
            return recall_text(source, len(raw), ref, "memory", offset, limit, query)

    def catalog(self, query=""):
        if not self.config.active:
            raise ValueError("记忆已关闭。")
        if not isinstance(query, str) or len(query) > 300:
            raise ValueError("搜索词最多 300 个字符。")
        found = []
        needle = query.casefold().strip()
        for scope, path in self._paths().items():
            try:
                ref, raw = _read_source(scope, path)
            except FileNotFoundError:
                continue
            title = {"g": "全局记忆", "p": "项目记忆"}.get(scope, f"自定义记忆 {scope}")
            raw = self.redact(raw)
            if not raw.strip() or not any(needle in v.casefold() for v in (raw, ref, title)):
                continue
            found.append(dict(kind="file", ref=ref, active_ref=ref, title=title, preview=raw.strip()[:300],
                              pinned=False, status="active", revision=ref.rsplit(":", 1)[1],
                              correction="", session_id="", timestamp="", request="", turn=0))
            if len(found) == 100:
                break
        found.extend(islice(work_items(self, query), 100 - len(found)))
        return found

    def inspect(self, ref, offset=0):
        if not self.config.active:
            raise ValueError("记忆已关闭。")
        if not isinstance(ref, str) or len(ref) > 128:
            raise ValueError("无效的记忆引用。")
        raw = self.redact(work_detail(self, ref)) if re.match(r"memory:[0-9]{4}-", ref) else self._original(ref)
        if type(offset) is not int or not 0 <= offset <= len(raw):
            raise ValueError("记忆偏移超出范围。")
        end = offset + 8000
        return {"text": raw[offset:end], "next_offset": end if end < len(raw) else None}

    def update(self, session_id, ref, revision, action, text=""):
        if not self.config.active:
            raise ValueError("记忆已关闭。")
        if not isinstance(text, str) or self.redact(text) != text:
            raise ValueError("更正内容包含敏感信息，请移除后再保存。")
        review = update_review(self, session_id, ref, revision, action, text)
        self._history_key = None
        return review

    def _resident_facts(self, budget, refs):
        """Reference verified facts across sessions without scanning old logs on each tool step."""
        directory = memory_directory(self.cwd, self.config)
        stamp = tuple((p.name, s.st_size, s.st_mtime_ns) for p in sorted(directory.glob("????-??-??.md"))
                      if not p.is_symlink() for s in (p.stat(),))
        key = (stamp, review_stamp(self), budget)
        if key != self._facts_key:
            rows, seen, selected = [], set(), []
            superseded = {}
            reviews = load_reviews(self)
            for item in get_facts(self.cwd, self.config):
                review = reviews.get(item["ref"])
                if review and (review.archived or review.correction) and item["request"] != "manual":
                    origin = (item["session_id"], item["request"])
                    superseded.setdefault(origin, set()).add(self.redact(item["text"]))
                if review and review.archived:
                    continue
                value = self.redact((review.correction if review else "") or item["text"])
                ref = review.active_ref(item["ref"]) if review else item["ref"]
                label = "偏好" if item["kind"] == "preference" else "事实"
                rows.append((bool(review and review.pinned), ref, label, value))
            for _, ref, label, value in sorted(rows, key=lambda row: not row[0]):
                line = f"[{ref}]{label} {json.dumps(value, ensure_ascii=False)}"
                if value not in seen and len(line) + 1 <= budget:
                    selected.append((ref, line, value))
                    budget -= len(line) + 1
                    seen.add(value)
            self._resident = selected
            self._superseded = superseded
            self._facts_key = key
        refs.extend(ref for ref, _, _ in self._resident)
        return "\n".join(line for _, line, _ in self._resident)

    def included_facts(self, refs):
        if not self.config.facts or self._facts_key is None:
            return set()
        return {text for ref, _, text in self._resident if ref in refs}

    def superseded(self, entry, label, value):
        if not self.config.facts or self._facts_key is None or entry.get("kind") != "dialogue":
            return False
        request = label.split(" ", 1)[1] if label.startswith("用户 request:") else entry["request"]
        return any(quote in value for quote in self._superseded.get((entry["session_id"], request), ()))

    def summarize_history(self, messages, conversation, refs):
        """Substitute a verified note only for a larger, completed user input on the wire."""
        if not (self.use and self.config.active and self.config.semantic and self.config.every_turn):
            return messages, ""
        notes = []
        result = list(messages)
        active = conversation.active_refs or [conversation.current_ref]
        for i, ref in conversation.request_positions.items():
            if ref in active or i >= len(messages):
                continue
            record = conversation.requests[int(ref.split(":")[1]) - 1]
            source = record.get("memory_summary")
            msg, original = messages[i], record["text"]
            if (not source or record.get("execution_input")
                    or msg["role"] != "user" or not isinstance(msg.get("content"), str)
                    or not msg["content"].startswith(original)):
                continue
            try:
                entry, review = resolve_work(self, source)
            except (ValueError, OSError):
                continue
            if review.archived or entry.get("kind") != "summary" or entry["request"] != ref:
                continue
            source = review.active_ref(source)
            note = self.redact(review.correction or entry["text"])
            view = f"[模型摘要，原文 {ref}，来源 {source}] {note}"
            if len(view.encode()) >= len(original.encode()):
                continue
            result[i] = {**msg, "content": view + msg["content"][len(original):]}
            if "_thinkflow_reads" in msg:
                shift = len(view) - len(original)
                result[i]["_thinkflow_reads"] = [
                    {**span, "start": span["start"] + shift, "end": span["end"] + shift}
                    for span in msg["_thinkflow_reads"]]
            refs.append(source)
            notes.append(view)
        return result, "\n".join(notes)

    def project(self, messages: list[dict], session_id: str, request: dict | None, refs: list[str],
                *, request_index: int | None = None):
        """Refresh files every generation. Search once per user input, never on tool output."""
        if not self.use or not self.config.active or not self.config.every_turn:
            return messages, "", ""
        fixed = self.observation_block(refs=refs)
        history = clock = ""
        positioned = (request and request_index is not None
                and 0 <= request_index < len(messages) and messages[request_index].get("role") == "user"
                and isinstance(messages[request_index].get("content"), str))
        if positioned and self.config.time_context and "received_at" in request:
            received = datetime.fromtimestamp(request["received_at"]).astimezone()
            gap = request.get("gap_seconds")
            clock = f"[用户消息时间 {received.isoformat(timespec='seconds')} 周{'一二三四五六日'[received.weekday()]}"
            if gap is not None:
                clock += f" 距上次用户输入 {gap}s"
            clock += "]"
        if positioned and self.config.recall_chars:
            try:
                key = (session_id, request["ref"], request["text"], self.config.recall_chars,
                       self.config.sediment_dir, self.config.conversations, self.config.failures,
                       self.config.semantic, self.config.facts, tuple(refs), review_stamp(self))
                if key != self._history_key:
                    selected = list(refs)
                    self._history = related_work(self, session_id, request["text"], selected)
                    self._history_refs = selected[len(refs):]
                    self._history_key = key
                history = self._history
            except (OSError, ValueError) as exc:
                self._history_key = None
                logging.getLogger(__name__).warning("未能读取项目记忆，本次跳过历史召回：%s", exc)
            if history:
                refs.extend(self._history_refs)
        history = "\n".join(v for v in (history, clock) if v)
        if history:
            messages = list(messages)
            messages[request_index], = with_observation([messages[request_index]], history)
        if fixed:
            if self.config.cache_layout == "tail":
                messages = with_observation(messages, fixed)
            else:
                messages = inject_memory_observation(messages, fixed)
        return messages, fixed, history

    def observation_block(self, *, refs: list[str] | None = None) -> str:
        if not self.config.active:
            return ""
        refs = [] if refs is None else refs
        resident = ""
        if self.config.facts:
            try:
                budget = min(2000, self.config.max_chars // 3) if self.config.max_chars > 0 else 2000
                resident = self._resident_facts(budget, refs)
            except (ValueError, OSError) as exc:
                logging.getLogger(__name__).warning("未能读取项目事实：%s", exc)
        files = self.read_text(refs=refs, reserved=len(resident) + 1 if resident else 0)
        text = "\n".join(v for v in (files, resident) if v)
        if not text:
            return ""
        return f"{MEMORY_HEADER}\n{text}\n{MEMORY_FOOTER}"


def inject_memory_observation(messages: list[dict], block: str) -> list[dict]:
    """Prefix stable background before history, without touching system or tool pairs."""
    result = list(messages)
    if not block:
        return result
    index = next((i for i, m in enumerate(result) if m.get("role") != "system"), len(result))
    first = result[index] if index < len(result) else {}
    if first.get("role") == "user" and isinstance(first.get("content"), str):
        result[index] = {**first, "content": block + "\n\n" + first["content"]}
    else:
        result.insert(index, {"role": "user", "content": block})
    return result
