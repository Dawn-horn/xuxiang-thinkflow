"""Workspace-local user edits. The source ledger stays immutable."""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .changes import MAX_GUARDED_FILE_BYTES, atomic_write_bytes, content_revision, read_optional_bytes
from .memory_sediment import editing, get_entry, memory_directory, workspace_id


def _encode(value) -> bytes:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


def split_revision(ref: str) -> tuple[str, str]:
    base, sep, suffix = ref.rpartition(":v")
    if sep and re.fullmatch("[0-9a-f]{16}", suffix):
        return base, suffix
    return ref, ""


@dataclass
class Review:
    revision: str = "0000000000000000"
    pinned: bool = False
    archived: bool = False
    correction: str = ""
    correction_id: str = ""
    events: list = field(default_factory=list)

    @property
    def status(self):
        if self.archived:
            return "archived"
        if self.correction:
            return "corrected"
        return "pinned" if self.pinned else "active"

    def active_ref(self, ref):
        return ref + ":v" + self.correction_id if self.correction else ref

    def apply(self, ref, when, session, action, text):
        if (not all(isinstance(v, str) for v in (ref, when, session, action, text))
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", session)
                or not datetime.datetime.fromisoformat(when).tzinfo):
            raise ValueError("无效的记忆变更来源。")
        if action == "correct":
            if not text.strip() or len(text) > 500 or "\0" in text:
                raise ValueError("更正内容须为 1–500 个字符。")
        elif text:
            raise ValueError("只有更正操作接受正文。")
        if self.archived and action != "restore":
            raise ValueError("请先恢复已归档的记忆。")

        event = [when, session, action, text]
        revision = content_revision(_encode([ref, self.revision, *event]))[:16]
        if action == "pin" and not self.pinned:
            self.pinned = True
        elif action == "unpin" and self.pinned:
            self.pinned = False
        elif action == "archive":
            self.archived = True
        elif action == "restore" and self.archived:
            self.archived = False
        elif action == "correct" and text != self.correction:
            self.correction, self.correction_id = text, revision
        elif action == "revert" and self.correction:
            self.correction = self.correction_id = ""
        else:
            raise ValueError("记忆操作无效或状态没有变化。")
        self.revision = revision
        self.events.append([*event, revision])


def _path(store) -> Path:
    return memory_directory(store.cwd, store.config) / "reviews" / (workspace_id(store.cwd) + ".json")


def review_stamp(store):
    """Atomic replacements by another CLI or desktop instance invalidate a search."""
    if not store.config.active:
        return None
    try:
        info = _path(store).stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def load_reviews(store) -> dict[str, Review]:
    raw = read_optional_bytes(_path(store)) if store.config.active else None
    return parse_reviews(raw) if raw is not None else {}


def parse_reviews(raw: bytes) -> dict[str, Review]:
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError
        reviews = {}
        for ref, events in data.items():
            if not isinstance(events, list) or not events:
                raise ValueError
            review = reviews[ref] = Review()
            for when, session, action, text, revision in events:
                review.apply(ref, when, session, action, text)
                if revision != review.revision:
                    raise ValueError
        return reviews
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("记忆管理记录损坏，已停止历史召回。请核对备份。") from exc


def encoded_reviews(reviews):
    data = _encode({key: value.events for key, value in reviews.items()})
    if len(data) > MAX_GUARDED_FILE_BYTES:
        raise ValueError("记忆管理记录超出本地原子保存的大小上限。")
    return data


def update_review(store, session_id, ref, revision, action, text="") -> Review:
    if not store.config.active:
        raise ValueError("记忆已关闭。")
    # Resolve a full source reference, never a caller-supplied filesystem path.
    get_entry(store.cwd, store.config, ref)
    path = _path(store)
    with editing(path.with_suffix(".lock")):
        reviews = load_reviews(store)
        review = reviews.setdefault(ref, Review())
        if review.revision != revision:
            raise ValueError("该条记忆已变化，请刷新后重新核对。")
        now = datetime.datetime.now().astimezone().isoformat()
        review.apply(ref, now, session_id, action, text)
        atomic_write_bytes(path, encoded_reviews(reviews))
    return review
