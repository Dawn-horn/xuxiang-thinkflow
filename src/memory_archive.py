"""Explicit workspace backup, additive restore and single-record sharing."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from .changes import (MAX_GUARDED_FILE_BYTES, atomic_write_bytes, content_revision,
                      read_optional_bytes, reject_symbolic_path)
from .memory_review import (_encode, _path as review_path, Review, encoded_reviews, load_reviews,
                            parse_reviews, split_revision)
from .memory_sediment import (_FRAME, _REF, _decode, _valid_plan, append_record, archive_frames,
                             editing, get_entry, memory_directory, workspace_id)


def _check(store):
    if not store.config.active:
        raise ValueError("记忆已关闭或处于临时模式。")


def _backup_path(store, filename):
    _check(store)
    if (not isinstance(filename, str) or not re.fullmatch(r"[\w-]{1,64}\.json", filename)
            or re.fullmatch(r"(?:con|prn|aux|nul|(?:com|lpt)[1-9¹²³])\.json", filename, re.I)):
        raise ValueError("请使用单个备份文件名，如 project-1.json。")
    path = Path(store.cwd) / ".thinkflow" / "backups" / filename
    reject_symbolic_path(path)
    return path


def _project_file(store):
    return Path(store.cwd) / ".thinkflow" / "memory" / "MEMORY.md"


def _guard(store, text):
    # Replacing text would invalidate the source revision. Refuse the entire export.
    if store.redact(text) != text:
        raise ValueError("记录含敏感信息，操作已停止。")
    return text


def _guard_fields(store, value):
    """A key can contain a quote, backslash or another character escaped on disk."""
    if isinstance(value, str):
        _guard(store, value)
    elif isinstance(value, (dict, list)):
        for field in value.values() if isinstance(value, dict) else value:
            _guard_fields(store, field)


def _validate(store, payload):
    if (not isinstance(payload, dict) or set(payload) != {"version", "workspace", "records", "reviews", "project"}
            or payload["version"] != 1 or payload["workspace"] != workspace_id(store.cwd)
            or not isinstance(payload["records"], dict)):
        raise ValueError("备份版本或工作区不匹配。")
    if payload["project"] is not None:
        if store.config.files or not isinstance(payload["project"], str):
            raise ValueError("当前配置不接受项目默认记忆文件。")
        _guard(store, payload["project"])
    reviews = parse_reviews(_encode(payload["reviews"]))
    if not reviews.keys() <= payload["records"].keys():
        raise ValueError("备份中的记忆修订缺少对应原始记录。")
    for review in reviews.values():
        for _, _, _, text, _ in review.events:
            _guard(store, text)
    days = defaultdict(list)
    for ref, raw in payload["records"].items():
        parts = _REF.fullmatch(ref)
        if not parts or not isinstance(raw, str):
            raise ValueError("无效的记忆备份引用。")
        day, offset = parts[1], int(parts[2])
        frame = raw.encode()
        match = _FRAME.fullmatch(frame)
        entry = _decode(match, day, offset, payload["workspace"]) if match else None
        if (not entry or entry["ref"] != ref or not _valid_plan(json.loads(match[3]))
                or len(entry["receipts"]) != len(match[4].splitlines())):
            raise ValueError("记忆来源或正文校验失败。")
        _guard_fields(store, entry)
        if entry.get("kind") == "summary":
            _guard_fields(store, json.loads(entry["text"]))
        days[day].append((offset, frame))
    # Bound sparse offsets as well as serialized bytes before allocating any gaps.
    if sum(max(pos + len(data) for pos, data in rows) for rows in days.values()) > MAX_GUARDED_FILE_BYTES:
        raise ValueError("备份还原范围超出 8 MiB 上限。")
    return reviews, days


def backup(store, filename):
    """Export verified records, including disabled categories, with their exact revisions."""
    path = _backup_path(store, filename)
    directory = memory_directory(store.cwd, store.config)
    with editing(review_path(store).with_suffix(".lock")), editing(directory / ".ledger.lock"):
        project = None if store.config.files else read_optional_bytes(_project_file(store))
        reviews = load_reviews(store)
        records = {}
        total = 0
        for entry, frame in archive_frames(store.cwd, store.config, strict=True):
            total += frame.end() - frame.start()
            if total > MAX_GUARDED_FILE_BYTES:
                raise ValueError("记忆备份超出 8 MiB 上限。")
            records[entry["ref"]] = frame[0].decode()
        payload = dict(version=1, workspace=workspace_id(store.cwd), records=records,
                       reviews={ref: row.events for ref, row in reviews.items()},
                       project=None if project is None else project.decode("utf-8"))
        _validate(store, payload)
        data = _encode(dict(payload=payload, sha256=content_revision(_encode(payload))))
        if len(data) > MAX_GUARDED_FILE_BYTES:
            raise ValueError("记忆备份超出 8 MiB 上限。")
        existing = read_optional_bytes(path)
        if existing is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(path, data)
        elif existing != data:
            raise ValueError("同名备份已存在，请换用其他名称。")
    return dict(file=filename, count=len(records), project_file=project is not None)


def restore(store, filename):
    """Verify the full backup and all merge conflicts before modifying a source."""
    raw = read_optional_bytes(_backup_path(store, filename))
    if raw is None:
        raise ValueError("找不到指定的工作区备份。")
    try:
        envelope = json.loads(raw)
        if (not isinstance(envelope, dict) or set(envelope) != {"payload", "sha256"}
                or content_revision(_encode(envelope["payload"])) != envelope["sha256"]):
            raise ValueError
    except (ValueError, RecursionError) as exc:
        raise ValueError("备份整体校验失败。") from exc
    payload = envelope["payload"]
    incoming, days = _validate(store, payload)
    directory = memory_directory(store.cwd, store.config)
    changes = {}
    added = 0
    with editing(review_path(store).with_suffix(".lock")), editing(directory / ".ledger.lock"):
        reviews = load_reviews(store)
        for ref, review in incoming.items():
            local = reviews.get(ref, Review())
            common = min(len(review.events), len(local.events))
            if review.events[:common] != local.events[:common]:
                raise ValueError("记忆修订历史冲突，未覆盖本地记录。")
            if common < len(review.events):
                reviews[ref] = review
        if payload["project"] is not None:
            path = _project_file(store)
            old, data = read_optional_bytes(path), payload["project"].encode()
            if old is None:
                changes[path] = data
            elif old != data:
                raise ValueError("项目记忆文件冲突，未覆盖本地内容。")
        for day, rows in days.items():
            path = directory / f"{day}.md"
            before = read_optional_bytes(path) or b""
            after = bytearray(before)
            for offset, frame in sorted(rows):
                occupied = after[offset:offset + len(frame)]
                if occupied == frame:
                    continue
                if occupied.strip(b"\n"):
                    raise ValueError("原始记忆位置冲突，未覆盖本地记录。")
                # Gaps may belong to other workspaces. Never export their bytes.
                if offset > len(after):
                    after.extend(b"\n" * (offset - len(after)))
                after[offset:offset + len(frame)] = frame
                added += 1
            if after != before:
                changes[path] = bytes(after)
        # Publish review state first, so restored archived entries never appear active.
        review_data = encoded_reviews(reviews)
        if added or review_data != (read_optional_bytes(review_path(store)) or b"{}"):
            atomic_write_bytes(review_path(store), review_data)
        for path, data in changes.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(path, data)
    return dict(file=filename, count=len(payload["records"]), added=added, project_file=payload["project"] is not None)


def _selection(store, ref, revision):
    _check(store)
    if not isinstance(ref, str):
        raise ValueError("无效的分享引用。")
    base, version = split_revision(ref)
    entry = get_entry(store.cwd, store.config, base)
    review = load_reviews(store).get(base, Review())
    if review.archived or revision != review.revision or (version and review.active_ref(base) != ref):
        raise ValueError("该记忆已归档或发生变化，请刷新后核对。")
    if review.correction:
        text = review.correction
    elif entry.get("kind") == "dialogue":
        raise ValueError("不能直接分享原始对话，请先更正为可分享的摘要。")
    elif "text" in entry:
        text = entry["text"]
        if entry["kind"] == "summary":
            _guard_fields(store, json.loads(text))
    else:
        facts = [*entry["decisions"], *(step["title"] for step in entry["steps"])]
        facts.extend(f"{r['tool']} {r['path']}" for r in entry["receipts"])
        facts.extend(f"{f['tool']} {f['status']} {f['reason']}" for f in entry.get("failures", ()))
        text = "\n".join(dict.fromkeys(facts))
    if not text.strip() or len(text) > 2000:
        raise ValueError("分享正文须为 1–2000 字符，请先更正为精简内容。")
    return _guard(store, text), f"{entry['workspace']}/{review.active_ref(base)}"


def share_preview(store, ref, revision) -> str:
    return _selection(store, ref, revision)[0]


def share(store, session_id, ref, target_cwd, revision) -> str:
    """Copy just the chosen active text and an opaque origin, without session metadata."""
    _check(store)
    if not isinstance(target_cwd, (str, Path)) or not Path(target_cwd).is_absolute():
        raise ValueError("请选择明确的目标工作区绝对路径。")
    target = Path(target_cwd)
    reject_symbolic_path(target)
    if not target.is_dir() or workspace_id(target) == workspace_id(store.cwd):
        raise ValueError("请选择另一个已存在的工作区。")
    with editing(review_path(store).with_suffix(".lock")):
        text, origin = _selection(store, ref, revision)
        return append_record(target, store.config, "shared", "manual", 0,
                             kind="shared", text=text, source=origin)
