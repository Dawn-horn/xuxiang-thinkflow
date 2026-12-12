"""Append typed records to daily Markdown. Read only verified workspace entries."""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import mmap
import os
import re
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath

from ..changes import reject_symbolic_path
from ..runtime_context import portable_root, thinkflow_home, workspace_identity

logger = logging.getLogger(__name__)
WRITE_TOOLS = {"write", "append", "edit", "mkdir", "touch", "copy"}
_REF = re.compile(r"memory:([0-9]{4}-[0-9]{2}-[0-9]{2}):([0-9]{1,17}):([a-f0-9]{32})")
_HEADER = re.compile(
    rb"\n## (\d\d:\d\d) " + "自动沉淀".encode() +
    rb" <!-- tf1:([a-f0-9]{32}) (.+) -->\n"
)
_FRAME = re.compile(_HEADER.pattern + rb"((?:- [^\n]*\n)*)\n")
_RECEIPT = re.compile(r"- `([a-z]+)` (.+) \(id=([^()\s]{1,128})\)")
_WINDOW = 512 * 1024
_BASE = {"workspace", "timestamp", "session_id", "turn", "request", "plan_id", "steps", "decisions"}
_FLAGS = {"dialogue": "conversations", "failure": "failures", "fact": "facts",
          "preference": "facts", "summary": "semantic"}


def enabled(config, kind="work"):
    if not config.active:
        return False
    return kind in ("work", "shared") or (kind in _FLAGS and getattr(config, _FLAGS[kind]))


@contextmanager
def editing(path):
    """Use a stable sibling as the lock. Atomic replacements change the inode."""
    reject_symbolic_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("其他进程正在修改记忆，请刷新后再操作。") from exc
        yield


def memory_directory(cwd, config) -> Path:
    workspace = Path(cwd).expanduser().resolve()
    if config.sediment_dir:
        return workspace / Path(config.sediment_dir).expanduser()
    if os.environ.get("THINKFLOW_HOME"):
        return thinkflow_home() / "memory"
    return workspace / ".thinkflow" / "memory"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:32]


def workspace_id(cwd) -> str:
    workspace = Path(cwd).expanduser().resolve()
    return _digest(workspace_identity(workspace, portable_root()).encode())


def _relative(path: str) -> bool:
    return (bool(path) and "\x00" not in path and not PureWindowsPath(path).anchor and "\\" not in path
            and ".." not in path.split("/"))


def _read_receipt(line: str) -> dict | None:
    if row := _RECEIPT.fullmatch(line):
        receipt = {"tool": row[1], "path": row[2], "id": row[3]}
    elif line.startswith("- @tf1 "):
        try:
            receipt = json.loads(line[7:])
        except (ValueError, RecursionError):
            return None
        if (not isinstance(receipt, dict) or set(receipt) != {"tool", "path", "id"}
                or not all(isinstance(value, str) for value in receipt.values())):
            return None
    else:
        return None
    if receipt["tool"] in WRITE_TOOLS and _relative(receipt["path"]) and 0 < len(receipt["id"]) <= 128:
        return receipt


def _valid_plan(data: dict) -> bool:
    def text(value, size):
        return isinstance(value, str) and 0 < len(value) <= size

    steps, decisions = data["steps"], data["decisions"]
    if not steps:
        return steps == [] and decisions == [] and data["plan_id"] == ""
    return (text(data["plan_id"], 128) and isinstance(steps, list) and len(steps) <= 20
            and isinstance(decisions, list) and len(decisions) <= 10
            and all(text(item, 500) for item in decisions)
            and all(isinstance(step, dict) and set(step) == {"id", "title", "evidence"}
                    and text(step["id"], 128) and text(step["title"], 200)
                    and isinstance(step["evidence"], list) and 1 <= len(step["evidence"]) <= 20
                    and all(text(ref, 128) for ref in step["evidence"]) for step in steps))


def _valid_record(data, lines):
    """New records share the original envelope but do not carry file/plan payloads."""
    if set(data) == _BASE:
        return True
    if not _BASE <= data.keys() or lines or data["steps"] != [] or not _valid_plan(data):
        return False
    extra = data.keys() - _BASE
    kind = data.get("kind")
    if kind == "dialogue":
        earlier = data.get("earlier", [])
        return (extra - {"earlier"} == {"kind", "user", "assistant"} and isinstance(earlier, list)
                and all(isinstance(item, dict) and set(item) == {"request", "user"}
                        and re.fullmatch(r"request:[1-9][0-9]*", item["request"])
                        and isinstance(item["user"], str) and item["user"].strip() for item in earlier)
                and all(isinstance(data[k], str) and data[k].strip() for k in ("user", "assistant")))
    if kind == "failure":
        return (extra == {"kind", "failures"} and isinstance(data["failures"], list) and data["failures"]
                and all(isinstance(item, dict) and set(item) == {"id", "tool", "status", "reason"}
                        and item["status"] in ("failed", "conflict")
                        and all(isinstance(v, str) and 0 < len(v) <= 256 for v in item.values())
                        for item in data["failures"]))
    if extra != {"kind", "text", "source"} or not isinstance(data["text"], str) or not data["text"].strip():
        return False
    if kind == "shared":
        return (len(data["text"]) <= 2000 and data["request"] == "manual"
                and re.fullmatch(r"[0-9a-f]{32}/" + _REF.pattern + r"(?::v[0-9a-f]{16})?", data["source"]))
    if kind not in ("fact", "preference", "summary") or len(data["text"]) > 500:
        return False
    if kind == "summary":
        summary = json.loads(data["text"])
        return isinstance(summary, dict) and summary and data["source"] == data["request"]
    if data["request"] == "manual":
        return data["source"] == "user"
    return data["source"] == data["request"] or re.fullmatch(r"receipt:[^\s]{1,160}", data["source"])


def _decode(match, day: str, offset: int, workspace_id: str) -> dict | None:
    clock, digest, metadata, lines = match.groups()
    if _digest(metadata + b"\n" + lines).encode() != digest:
        return None
    try:
        data = json.loads(metadata)
        if not isinstance(data, dict) or not _valid_record(data, lines):
            return None
        stamp = datetime.datetime.fromisoformat(data["timestamp"])
        manual = data["request"] == "manual" and data.get("kind") in ("fact", "preference", "shared")
        if (data["workspace"] != workspace_id or stamp.date().isoformat() != day
                or stamp.strftime("%H:%M") != clock.decode() or stamp.tzinfo is None
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", data["session_id"])
                or (not manual and not re.fullmatch(r"request:[1-9][0-9]*", data["request"]))
                or type(data["turn"]) is not int or (data["turn"] != 0 if manual else data["turn"] <= 0)):
            return None
        if not _valid_plan(data):
            data.update(plan_id="", steps=[], decisions=[])
        receipts = [receipt for line in lines.splitlines() if (receipt := _read_receipt(line.decode()))]
    except (ValueError, TypeError, RecursionError):
        return None
    if receipts or data["steps"] or data.get("kind"):
        return dict(data, receipts=receipts, ref=f"memory:{day}:{offset}:{digest.decode()}")


def iter_entries(cwd, config, *, limit=100):
    """Newest first, scanning at most 31 dates, 512 KiB per date and 4 MiB total."""
    if not enabled(config) or limit <= 0:
        return
    identifier = workspace_id(cwd)
    directory = memory_directory(cwd, config)
    today = datetime.date.today()
    budget = 4 * 1024 * 1024
    for age in range(31):
        day = (today - datetime.timedelta(days=age)).isoformat()
        path = directory / f"{day}.md"
        try:
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as stream:
                size = stream.seek(0, os.SEEK_END)
                start = stream.seek(max(0, size - min(budget, _WINDOW)))
                block = stream.read(size - start)
        except OSError:
            continue
        budget -= len(block)
        for match in reversed(list(_FRAME.finditer(block))):
            entry = _decode(match, day, start + match.start(), identifier)
            if entry and enabled(config, entry.get("kind", "work")):
                yield entry
                limit -= 1
                if not limit:
                    return
        if not budget:
            return


def archive_frames(cwd, config, *, strict=False):
    """Read verified raw frames for backup, including categories hidden by current settings."""
    if not enabled(config):
        return
    identifier = workspace_id(cwd)
    directory = memory_directory(cwd, config)
    try:
        logs = sorted((p for p in directory.iterdir()
                       if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.md", p.name)), reverse=True)
    except OSError:
        if strict:
            raise
        return
    for path in logs:
        try:
            if strict:
                reject_symbolic_path(path)
            if not path.is_file() or path.is_symlink():
                continue
            with path.open("rb") as stream:
                if not stream.seek(0, os.SEEK_END):
                    continue
                with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    end = len(data)
                    while (end := data.rfind(b"\n## ", 0, end)) >= 0:
                        match = _FRAME.match(data, end)
                        if match and (entry := _decode(match, path.stem, end, identifier)):
                            yield entry, match
                        elif strict and (header := _HEADER.match(data, end)):
                            # A backup must not turn a corrupt local record into a silent omission.
                            metadata = json.loads(header[3])
                            if not isinstance(metadata, dict) or metadata.get("workspace") == identifier:
                                raise ValueError("项目记忆来源校验失败，未创建备份。")
        except OSError:
            if strict:
                raise
            continue


def iter_archive(cwd, config):
    """Manual lookup includes all dates but only the enabled categories."""
    for entry, _ in archive_frames(cwd, config):
        if enabled(config, entry.get("kind", "work")):
            yield entry


def get_facts(cwd, config):
    if enabled(config, "fact"):
        for entry in iter_archive(cwd, config):
            if entry.get("kind") in ("fact", "preference"):
                yield entry


def get_entry(cwd, config, ref: str) -> dict:
    """Read one append-only record even after it leaves the recent scan window."""
    parts = _REF.fullmatch(ref) if isinstance(ref, str) else None
    if not enabled(config) or not parts:
        raise ValueError("Invalid memory reference or memory disabled")
    day, offset = parts[1], int(parts[2])
    path = memory_directory(cwd, config) / f"{day}.md"
    try:
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing or unverified memory entry")
        with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            match = _FRAME.match(data, offset)
            entry = _decode(match, day, offset, workspace_id(cwd)) if match else None
    except OSError as exc:
        raise ValueError("Cannot read memory entry") from exc
    if not entry or entry["ref"] != ref or not enabled(config, entry.get("kind", "work")):
        raise ValueError("Missing or unverified memory entry")
    return entry


def append_record(cwd, config, session_id, request, turn, *, lines="", **fields) -> str:
    """Serialize every category with the same checksum, byte offset and workspace binding."""
    if not enabled(config, fields.get("kind", "work")):
        raise ValueError("该类记忆已关闭。")
    now = datetime.datetime.now().astimezone()
    day = now.date().isoformat()
    workspace = workspace_id(cwd)
    metadata = json.dumps({
        "timestamp": now.isoformat(), "workspace": workspace, "session_id": session_id,
        "turn": turn, "request": request, "plan_id": "", "steps": [], "decisions": [], **fields,
    }, ensure_ascii=False, separators=(",", ":")).replace(">", "\\u003e")
    digest = _digest((metadata + "\n" + lines).encode())
    frame = f"\n## {now:%H:%M} 自动沉淀 <!-- tf1:{digest} {metadata} -->\n{lines}\n".encode()
    match = _FRAME.fullmatch(frame)
    if not match or not _decode(match, day, 0, workspace):
        raise ValueError("无效的记忆内容或来源。")
    directory = memory_directory(cwd, config)
    path = directory / f"{day}.md"
    with editing(directory / ".ledger.lock"):
        reject_symbolic_path(path)
        if path.exists() and not path.is_file():
            raise ValueError("Expected a regular daily log")
        with path.open("ab") as stream:
            offset = stream.tell()
            stream.write(frame)
    return f"memory:{day}:{offset}:{digest}"


def remember(store, session_id, request, turn, kind, text, source="") -> str:
    """Persist one explicit fact, preference, or structured semantic note."""
    if kind not in ("fact", "preference", "summary") or not enabled(store.config, kind):
        raise ValueError("该类记忆已关闭。")
    if request != "manual" and not store.contribute:
        raise ValueError("当前会话已停止贡献记忆。")
    if not isinstance(text, str) or not text.strip() or len(text) > 500 or "\0" in text:
        raise ValueError("记忆正文须为 1–500 个字符。")
    source = source or ("user" if request == "manual" else request)
    if not isinstance(source, str) or any(store.redact(value) != value for value in (text, source)):
        raise ValueError("记忆包含敏感内容，请移除后再保存。")
    return append_record(store.cwd, store.config, session_id, request, turn,
                         kind=kind, text=text, source=source)


class SedimentObserver:
    def __init__(self, agent):
        self._agent = agent
        self._workspace = Path(agent.executor.cwd).resolve()
        self._workspace_id = workspace_id(self._workspace)
        self._config = agent.config.memory
        self._writes: list[dict] | None = None
        self._pending_decisions: set[str] = set()

    def _decisions(self, plan: dict) -> dict[str, str]:
        # A branch may inherit the task plan but must not consume markers from
        # a different workspace or journal. Only fingerprints enter the snapshot.
        prefix = f"{self._workspace_id}:{self._agent.memory_session_id}:"
        result = {}
        for item in plan.get("context", {}).get("decisions", []):
            text = " ".join(self._redact(item).split())[:500]
            if text:
                result[_digest((prefix + text).encode())] = text
        return result

    def snapshot(self) -> list[str]:
        return sorted(self._pending_decisions)

    def restore(self, data=None):
        self._writes = None
        self._pending_decisions.clear()
        if isinstance(data, list) and 0 < len(data) <= 10:
            self._pending_decisions.update(key for key in self._decisions(self._agent.task_plan) if key in data)

    def __call__(self, event: dict):
        kind = event["type"]
        if not self._agent.memory.contribute or not enabled(self._config):
            return
        if kind == "run_finished":
            if (self._config.conversations and not self._agent.memory.scheduled
                    and not event["cancelled"] and not event["error"]
                    and event["stopped_reason"] == "completed" and self._agent._delivered_answer):
                self._record_dialogue(event["turn"])
            return
        if kind == "turn_started":
            self._writes = []
            self._failures = []
            # validate_plan replaces the previous object and never mutates it.
            self._before = self._agent.task_plan
            self._updated = None
            self._plan_id = ""
            return
        if self._writes is None:
            return
        if kind == "plan_updated":
            self._updated = event["plan"]
            self._plan_id = ""
        if kind == "tool_completed":
            if event["status"] != "success":
                if self._config.failures and event["status"] in ("failed", "conflict"):
                    self._failures.append(self._failure(event))
            elif event["tool"] in WRITE_TOOLS:
                self._writes.append(event)
            elif event["tool"] == "update_plan" and self._updated is not None:
                self._plan_id = event["id"]
            return
        if kind != "turn_finished":
            return
        writes, self._writes = self._writes, None
        if self._failures:
            self._record(event["turn"], kind="failure", failures=self._failures)
        if not self._config.auto_sediment or event["error"] or event["failed"] or not (writes or self._plan_id):
            return
        self._append_log(writes, event["turn"])

    def _redact(self, value: str) -> str:
        executor = self._agent.executor
        return executor.security.redact_text(executor.redact_output(value))

    def _record(self, turn, **fields):
        if not self._agent.conversation.current_ref:
            return  # A low-level provider turn with no admitted user input has no source to cite.
        try:
            return append_record(self._workspace, self._config, self._agent.memory_session_id,
                                 self._agent.conversation.current_ref, turn, **fields)
        except (OSError, ValueError) as exc:
            logger.warning("Could not append the memory log: %s", exc)

    def _record_dialogue(self, turn):
        # Only the original prompt and final visible answer. No expanded inputs,
        # intermediate generations, reasoning blocks or native tool results.
        final = self._agent.messages[-1]
        if final.get("role") != "assistant" or final.get("tool_calls"):
            return
        answer = final.get("content")
        if isinstance(answer, list):
            answer = self._agent.view.strip_command_blocks(
                "".join(b["text"] for b in answer if b.get("type") == "text"))
        conversation = self._agent.conversation
        user = conversation.requests[-1]["text"]
        if answer and answer.strip() and user.strip():
            fields = {}
            if conversation.active_refs:
                fields["earlier"] = [{"request": ref, "user": self._redact(conversation.original_text(ref))}
                                     for ref in conversation.active_refs[:-1]]
            self._record(turn, kind="dialogue", user=self._redact(user), assistant=self._redact(answer), **fields)

    def _failure(self, event):
        # A process error can be its entire stderr. Keep the exit status, never the stream.
        tool = event["tool"]
        reason = event["status"]
        if event.get("timed_out"):
            reason = "timeout"
        elif event.get("exit_code") is not None:
            reason = f"exit_code={event['exit_code']}"
        elif tool in WRITE_TOOLS or tool in ("read", "list_files", "grep", "glob"):
            error = (event.get("error") or reason).partition("\n")[0]
            try:
                relative = self._target(event)
            except (OSError, ValueError):
                relative = ""
            if relative:
                reason = f"{relative} {self._redact(error.replace(str(self._workspace), '.'))}"[:256]
        return {"id": self._redact(event["id"]), "tool": self._redact(tool),
                "status": event["status"], "reason": reason}

    def _plan_changes(self):
        if not self._plan_id or self._updated is not self._agent.task_plan:
            return [], []
        old = {s["id"]: s for s in self._before["steps"]}
        steps = []
        for step in self._updated["steps"]:
            if step["status"] != "completed" or not step["evidence"] or old.get(step["id"]) == step:
                continue
            steps.append({"id": self._redact(step["id"]), "title": " ".join(self._redact(step["title"]).split())[:200],
                          "evidence": [self._redact(ref) for ref in step["evidence"]]})
        # A decision often precedes the first completed step. Carry only decisions
        # still present in this validated plan, until an evidenced step is saved.
        previous = self._decisions(self._before)
        pending = {key: value for key, value in self._decisions(self._updated).items()
                   if key not in previous or key in self._pending_decisions}
        self._pending_decisions = set(pending)
        return steps, list(pending.values()) if steps else []

    def _target(self, receipt):
        raw = receipt.get("dest") or receipt.get("path")
        if not raw:
            return ""
        target = (self._workspace / os.path.expanduser(raw)).resolve()
        if not target.is_relative_to(self._workspace):
            return ""
        return self._redact(target.relative_to(self._workspace).as_posix())

    def _receipt_line(self, receipt: dict) -> str:
        relative = self._target(receipt)
        identifier = self._redact(receipt["id"])
        if not _relative(relative) or not 0 < len(identifier) <= 128:
            return ""
        if relative.isprintable() and re.fullmatch(r"[^()\s]{1,128}", identifier):
            return f"- `{receipt['tool']}` {relative} (id={identifier})\n"
        # Keep the Markdown row on one physical line even for POSIX newlines,
        # Unicode separators and provider call IDs containing delimiters.
        fields = {"tool": receipt["tool"], "path": relative, "id": identifier}
        return "- @tf1 " + json.dumps(fields, separators=(",", ":")) + "\n"

    def _append_log(self, writes: list[dict], turn: int):
        steps, decisions = self._plan_changes()
        lines = []
        for receipt in writes:
            try:
                if line := self._receipt_line(receipt):
                    lines.append(line)
            except (OSError, ValueError):
                logger.warning("Skipped an unresolvable memory receipt path")
        if not lines and not steps:
            return
        recorded = self._record(turn, lines="".join(lines), plan_id=self._redact(self._plan_id) if steps else "",
                                steps=steps, decisions=decisions)
        if recorded and steps:
            self._pending_decisions.clear()
