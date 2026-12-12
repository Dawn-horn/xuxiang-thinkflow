"""Private NDJSON desktop transport for the shared ThinkFlow runtime.

No network listener and no renderer-side execution. Commands are journaled before
execution; unresolved intents require explicit acknowledgement after a restart.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import uuid

from .runtime import create_agent, resolve_system_prompt, build_agent_config
from .runtime_context import portable_root, workspace_identity
from .provider import normalize_max_tokens, thinking_kind, thinking_setting, thinking_label, validate_thinking_budget
from .model_registry import merge_active_provider
from .memory_inject import MemoryConfig
from .goals import SessionAssistant
from .configuration import RUNTIME_CONFIG_FIELDS, validate_runtime_settings
from .desktop_terminal import DesktopTerminals
from .desktop_catalog import runtime_catalog, read_catalog_skill
from .desktop_config import desktop_security, validate_desktop_runtime
from .interfaces import deepseek_environment_key
from .session import SessionStore
from .security import SecurityPolicy
from .workspace_git import git_diff, git_status
from .portable_environment import load_portable_keys


DEFAULT_CONFIG = {
    "provider": "openai", "base_url": "", "api_path": "", "model": "", "api_key": "",
    "max_tokens": None, "max_run_turns": 40, "max_run_seconds": 1800,
    "enable_native_tools": False,
    "use_builtin_system_prompt": True, "system_prompt": "",
    "security_profile": "balanced",
    "thinking_budget": 0, "thinking_mode": "disabled", "reasoning_effort": "high", "stream_options_include_usage": True,
    "memory": asdict(MemoryConfig()),
    "goals_enabled": False, "roles_enabled": False,
    "providers": {},
    "active_provider": "",
}
SESSION_ID = re.compile(r"^[a-f0-9]{32}$")
COMMAND_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
INPUT_PENDING = {"received", "queued"}
INPUT_TERMINAL = {"completed", "awaiting_input", "failed", "cancelled", "interrupted"}
WORKSPACE_TOOLS = {"git_status", "git_diff", "terminal_list", "terminal_create",
                   "terminal_input", "terminal_resize", "terminal_close"}


class DesktopService:
    def __init__(self, emit=None, *, secrets=()):
        self.emit = emit or (lambda event: None)
        self.data_dir: Path | None = None
        self.cwd = ""
        self.portable_root = portable_root()
        self.config = dict(DEFAULT_CONFIG)
        self.agent = None
        self.store = None
        self.session_id = ""
        self.title = "新会话"
        self.title_custom = False
        self.pinned = False
        self.archived = False
        self.navigation_warning = ""
        self.transcript: list[dict] = []
        self.status = "idle"
        self.last_error = ""
        self.task: asyncio.Task | None = None
        self.pending_approval = None
        self.approval_future = None
        self.recovery: list[dict] = []
        self.active_intents: dict[str, dict] = {}
        self._reply_index = None
        self._last_event_state = 0.0
        self._shutdown = False
        self._secrets: set[str] = set(secrets)
        self.terminals = DesktopTerminals(self.emit, self._clean, self._secrets.copy)
        self.stream_id = uuid.uuid4().hex
        self.seq = 0
        self.input_commands: list[dict] = []
        self._durable_inputs: list[dict] = []
        self.queue_paused = False
        self.queue_pause_reason = ""
        self._input_lock = asyncio.Lock()
        self._active_command = None
        self._closing = False
        self._workspace_mutating = False
        self.assistant = SessionAssistant()
        self._goal_evidence = None
        self._goal_confirmed = False

    def _clean(self, value):
        # Exact configured secrets never enter events, persisted snapshots or exports.
        if isinstance(value, str):
            for key in sorted(self._secrets, key=len, reverse=True):
                value = value.replace(key, "[REDACTED]")
            return value
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items() if k not in ("api_key", "deepseek_api_key")}
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        return value

    def _emit(self, event):
        self.seq += 1
        event = {**event, "stream_id": self.stream_id, "seq": self.seq, "session_id": self.session_id}
        if event.get("type") == "state" and event.get("state"):
            event["state"] = {**event["state"], "stream_id": self.stream_id, "seq": self.seq, "session_id": self.session_id}
        self.emit(self._clean(event))

    def _publish_state(self):
        self._emit({"type": "state", "state": self.state()})
        return self.state()

    def _require_idle(self):
        if self._workspace_mutating:
            raise ValueError("文件恢复正在进行，请稍后再操作。")
        if self.task and not self.task.done():
            raise ValueError("请先停止当前运行，再切换工作区、会话或配置。")

    @property
    def workspace_key(self):
        return workspace_identity(Path(self.cwd), self.portable_root) if self.cwd else ""

    @property
    def session_root(self):
        canonical = os.path.normcase(self.workspace_key)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
        return self.data_dir / "workspaces" / digest / "sessions"

    def _session_path(self, session_id):
        if not SESSION_ID.fullmatch(str(session_id)):
            raise ValueError("无效会话编号。")
        return self.session_root / f"{session_id}.json"

    @property
    def journal_path(self):
        return self._session_path(self.session_id).with_suffix(".jsonl")

    def _journal(self, event, *, session_id=None):
        journal_path = self._session_path(session_id).with_suffix(".jsonl") if session_id else self.journal_path
        journal_path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._clean({"time": time.time(), **event})
        with journal_path.open("a+b") as stream:
            if stream.tell():
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b"\n":
                    stream.seek(0)
                    committed_end = stream.read().rfind(b"\n") + 1
                    stream.truncate(committed_end)
                    stream.seek(0, os.SEEK_END)
            stream.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())

    def _save(self, *, history=False, incremental=False):
        if not self.agent or not self.store:
            return
        self._assign_message_ids()
        snapshot = self.agent.to_snapshot()
        snapshot["desktop"] = {
            "id": self.session_id, "cwd": self.workspace_key, "title": self.title,
            "title_custom": self.title_custom,
            "pinned": self.pinned, "archived": self.archived,
            "updated_at": time.time(), "status": self.status,
            "transcript": self.transcript, "recovery": self.recovery,
            "last_error": self.last_error,
            "input_commands": self.input_commands, "queue_paused": self.queue_paused,
            "queue_pause_reason": self.queue_pause_reason,
            "assistant": self.assistant.snapshot(),
            "stream_id": self.stream_id, "seq": self.seq,
        }
        self.store.save(self._clean(snapshot), history=history, incremental=incremental)
        self._durable_inputs = copy.deepcopy(self.input_commands)

    def _config_for_agent(self):
        config = merge_active_provider(self.config)
        config["security"] = desktop_security(config, self.cwd or ".")
        config["model_discovery"] = {"enabled": True, **config.get("model_discovery", {})}
        return config

    async def _replace_agent(self, snapshot=None, *, output_dir, close_previous=True, session_id=None):
        config = self._config_for_agent()
        system = resolve_system_prompt(config, cwd=self.cwd)
        candidate = create_agent(config, system, self.cwd,
                                 event_sink=self._on_agent_event, approval_handler=self._approval,
                                 steering_source=self._take_steering)
        try:
            candidate.desktop_session_id = session_id or self.session_id
            if getattr(candidate, "interfaces", None):
                candidate.interfaces.desktop_policy = True
            candidate.set_output_secrets(self._secrets)
            candidate.bind_output_store(output_dir)
            if snapshot:
                candidate.load_snapshot(snapshot)
                # A syntactically valid snapshot can still contain unusable runtime
                # state. Check presentation inputs before closing the current agent.
                candidate.message_stats()
                candidate.usage.to_dict()["totals"]
        except Exception:
            await candidate.close()
            raise
        if self.agent and close_previous:
            await self.agent.close()
        self.agent = candidate

    def _on_agent_event(self, event):
        kind = event.get("type")
        if self.config.get("verbose") and kind in ("parser_error", "provider_protocol_error"):
            code = event.get("error_kind") or event.get("kind") or "unknown"
            self._emit({"type": "status_notice", "message": f"工具协议诊断 · {code}"})
        if kind in ("run_finished", "approval_required"):
            # The service emits these only after its own lifecycle state is ready.
            return
        if kind == "text_delta":
            if self._reply_index is None:
                self._reply_index = len(self.transcript)
                self.transcript.append({"id": uuid.uuid4().hex, "role": "assistant", "content": ""})
            self.transcript[self._reply_index]["content"] += event.get("text", "")
            event = {**event, "message_id": self.transcript[self._reply_index]["id"]}
        if kind in ("tool_started", "tool_completed"):
            intent_key = f"{event.get('channel', 'stream')}:{event.get('id', '')}"
            if kind == "tool_started":
                self._journal(event)
                self.active_intents[intent_key] = event
                self._save(incremental=True)
            else:
                if self._goal_evidence is not None and event.get("status") == "success":
                    if event["tool"] == "update_plan":
                        self._goal_confirmed = any(
                            step["id"] == self._active_command and step["status"] == "completed"
                            and step["evidence"] and set(step["evidence"]) <= self._goal_evidence
                            for step in self.agent.task_plan["steps"])
                    else:
                        self._goal_evidence.add(event["id"])
                # Snapshot must precede the completed journal marker: after a crash
                # an extra unresolved intent is safer than losing a committed receipt.
                self._save(incremental=True)
                self._journal(event)
                self.active_intents.pop(intent_key, None)
        elif kind == "turn_finished":
            self._save()
        elif kind == "plan_updated":
            self._save()
        elif kind == "steering_applied":
            for incoming in event['messages']:
                item = self._find_input(incoming['id'])
                self._transition_input(item, 'running')
                message = {'id': uuid.uuid4().hex, 'role': 'user', 'content': item['prompt']}
                if item.get('attachments'):
                    message['attachments'] = copy.deepcopy(item['attachments'])
                self.transcript.append(message)
            self._reply_index = None
            self._save()
        self._emit(event)
        if kind in ("plan_updated", "steering_applied"):
            self._emit({"type": "state", "state": self.state()})

    async def _approval(self, tool, tool_input):
        request_id = uuid.uuid4().hex
        self.pending_approval = {"request_id": request_id, "tool": tool, "input": tool_input}
        self.status = "approval"
        self.approval_future = asyncio.get_running_loop().create_future()
        self._emit({"type": "approval_required", **self.pending_approval})
        self._emit({"type": "state", "state": self.state()})
        try:
            return await self.approval_future
        finally:
            self.pending_approval = None
            self.approval_future = None
            self.status = "running"

    def sessions(self):
        if not self.cwd or not self.data_dir:
            return []
        result = []
        workspace_key = self.workspace_key
        for path in self.session_root.glob("*.json"):
            try:
                data = SessionStore.inspect(path)
                meta = data.get("desktop", {})
                if meta.get("cwd") != workspace_key:
                    continue
                title = meta.get("title", "新会话")
                if not isinstance(title, str):
                    continue
                updated_at = meta.get("updated_at", path.stat().st_mtime)
                if (not SESSION_ID.fullmatch(path.stem) or isinstance(updated_at, bool)
                        or not isinstance(updated_at, (int, float)) or not math.isfinite(updated_at)):
                    continue
                result.append({"id": path.stem, "title": title,
                               "pinned": meta.get("pinned") is True,
                               "archived": meta.get("archived") is True,
                               "updated_at": updated_at})
            except (OSError, ValueError, TypeError, AttributeError):
                continue
        return sorted(result, key=lambda item: item["updated_at"], reverse=True)

    def state(self):
        self._assign_message_ids()
        usage = {}
        ledger = []
        context = {"messages": 0, "chars": 0, "compactions": 0}
        if self.agent:
            totals = self.agent.usage.to_dict()["totals"]
            usage = {**totals, "commands": len(self.agent.context.records) + self.agent.context.archived_records,
                     "reported": totals['usage_complete']}
            fields = ("id", "tool", "path", "dest", "status", "flow", "risk", "error",
                      "bytes_written", "output_summary", "content_hash", "exit_code")
            ledger = [{name: (getattr(record, name, None)[:4000] if isinstance(getattr(record, name, None), str)
                              else getattr(record, name, None)) for name in fields}
                      for record in self.agent.context.records[-500:]]
            context = self.agent.message_stats()
            context["archived_records"] = self.agent.context.archived_records
        # A long transcript must never exceed the private transport's frame cap.
        # This is a presentation window only; persisted history remains complete.
        visible_messages = []
        for message in self.transcript[-120:]:
            content = message.get("content", "")
            if len(content) > 32000:
                content = "[此条内容较长，界面仅显示末尾32000字符；完整内容保留在本机，导出上限1600万字符。]\n\n" + content[-32000:]
            visible_messages.append({"id": message["id"], "role": message["role"], "content": content,
                                     **({"attachments": message["attachments"]} if message.get("attachments") else {})})
        runtime = self.agent.config if self.agent else build_agent_config(
            self._config_for_agent(), system_prompt='', cwd=self.cwd or '.')
        provider = runtime.provider
        web = runtime.interfaces.web
        policy = runtime.security
        return self._clean({
            "cwd": self.cwd, "workspace_key": self.workspace_key, "status": self.status, "config": {
                **{k: v for k, v in self.config.items() if k != "api_key"},
                "has_api_key": bool(self.config.get("api_key")),
                "has_deepseek_api_key": bool(web.deepseek_api_key),
                "has_deepseek_env_key": bool(deepseek_environment_key(web.deepseek_base_url)),
            },
            "effective_security": {
                "allowed_roots": policy.normalized_roots(self.cwd) if self.cwd else
                                 (["."] if self.config["security_profile"] != "open" else policy.allowed_roots),
                "read_only": policy.read_only, "allow_sensitive_paths": policy.allow_sensitive_paths,
                "bash_policy": policy.bash_policy, "approval_mode": policy.approval_mode,
                "env_passthrough": policy.env_passthrough, "bash_timeout_seconds": policy.bash_timeout_seconds,
                "max_bash_output_chars": policy.max_bash_output_chars,
            },
            "session_id": self.session_id, "sessions": self.sessions(),
            "assistant": self.assistant.view(self.config, self.input_commands, time.time()),
            "stream_id": self.stream_id, "seq": self.seq,
            "input_queue": [self._input_receipt(item) for item in self.input_commands
                            if item["status"] in INPUT_PENDING | {"running"}],
            "queue_paused": self.queue_paused, "queue_pause_reason": self.queue_pause_reason,
            "navigation_warning": self.navigation_warning,
            "messages": visible_messages, "ledger": ledger, "usage": usage,
            "transcript_window": {"total": len(self.transcript), "shown": len(visible_messages)},
            "context": context, "pending_approval": self.pending_approval,
            "thinking": {"kind": thinking_kind(provider), "setting": thinking_setting(provider),
                         "label": thinking_label(provider), "output_limit": provider.max_tokens},
            "task_plan": copy.deepcopy(getattr(self.agent, "task_plan", {"explanation": "", "steps": []})),
            "last_error": self.last_error, "recovery_required": bool(self.recovery),
            "recovery": self.recovery,
        })

    @staticmethod
    def _validate_config(config):
        validate_desktop_runtime(config)
        validate_runtime_settings(config)
        build_agent_config(config, system_prompt='', cwd='.')
        if config["provider"] not in ("openai", "anthropic"):
            raise ValueError("模型协议须为 openai 或 anthropic。")
        if config["security_profile"] not in ("balanced", "read-only", "open"):
            raise ValueError("无效权限模式。")
        if config["thinking_mode"] not in ("disabled", "enabled") or config["reasoning_effort"] not in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
            raise ValueError("无效思考模式或推理强度。")
        if type(config['thinking_budget']) is not int or config['thinking_budget'] < 0:
            raise ValueError('思考预算须为非负整数。')
        if type(config["stream_options_include_usage"]) is not bool:
            raise ValueError("用量流选项须为布尔值。")
        if type(config["use_builtin_system_prompt"]) is not bool:
            raise ValueError("工程指引选项须为布尔值。")
        for field in ("base_url", "api_path", "model", "api_key", "system_prompt"):
            if not isinstance(config[field], str):
                raise ValueError(f"{field} 须为文本。")
        budget = normalize_max_tokens(config["max_tokens"])
        if budget is not None and budget > 1_000_000:
            raise ValueError("输出上限最多为 1000000 个 token。")
        if config["provider"] == "anthropic" and budget is None:
            raise ValueError("Anthropic 必须设置正整数 max_tokens，不支持省略输出预算。")
        config["max_tokens"] = budget
        if config['provider'] == 'anthropic':
            validate_thinking_budget(build_agent_config(config, system_prompt='', cwd='.').provider, config['thinking_budget'])
        for name, maximum in (("max_run_turns", 1000), ("max_run_seconds", 86400)):
            value = config[name]
            if value is None:
                continue
            minimum = 0 if name == 'max_run_seconds' else 1
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not minimum <= value <= maximum:
                raise ValueError(f"{name} 须在 {minimum}–{maximum} 之间，或使用 null 取消限额。")
            if name != "max_run_seconds" and int(value) != value:
                raise ValueError(f"{name} 须为整数。")

    async def configure(self, params):
        self._require_idle()
        if set(params) - DEFAULT_CONFIG.keys() - set(RUNTIME_CONFIG_FIELDS) - {"clear_api_key", "replace_runtime_config"}:
            raise ValueError("桌面配置中存在不支持的字段。")
        if any(type(params.get(key, False)) is not bool for key in ("clear_api_key", "replace_runtime_config")):
            raise ValueError("清除密钥和替换配置须使用布尔值。")
        candidate = dict(self.config)
        if params.get('replace_runtime_config'):
            for key in RUNTIME_CONFIG_FIELDS:
                candidate.pop(key, None)
        for key, value in params.items():
            if key in DEFAULT_CONFIG or key in RUNTIME_CONFIG_FIELDS:
                if key == "api_key" and value == "" and not params.get("clear_api_key"):
                    continue
                candidate[key] = value
        if params.get("clear_api_key"):
            candidate["api_key"] = ""
        self._validate_config(candidate)
        interfaces = candidate.get("interfaces", {})
        web = interfaces.get("web", {})
        image_env = interfaces.get("image_generation", {}).get("bearer_token_env")
        self._secrets.update(s for s in (
            candidate.get("api_key"), web.get("deepseek_api_key"), os.environ.get("DEEPSEEK_API_KEY"),
            os.environ.get(image_env) if image_env else None,
        ) if s)
        previous = self.config
        self.config = candidate
        try:
            if self.agent:
                old_agent = self.agent
                await self._replace_agent(old_agent.to_snapshot(), output_dir=self.store.output_dir)
                self.agent.role_prompt = self.assistant.role_prompt(self.config)
                self.agent.last_input_tokens_estimate = old_agent.last_input_tokens_estimate
                self.agent.last_input_token_breakdown = old_agent.last_input_token_breakdown
                self._attach_change_store()
        except Exception:
            self.config = previous
            raise
        return self._publish_state()

    async def _new_session(self, *, snapshot=None, transcript=None, close_previous=True):
        self._require_idle()
        if not self.cwd:
            raise ValueError("请先选择工作区。")
        session_id = uuid.uuid4().hex
        store = SessionStore(str(self._session_path(session_id)), cwd=self.cwd)
        await self._replace_agent(snapshot, close_previous=close_previous, output_dir=store.output_dir,
                                  session_id=session_id)
        self.session_id = session_id
        self.store = store
        self.assistant = SessionAssistant()
        self.agent.role_prompt = ""
        self.transcript = copy.deepcopy(transcript or [])
        self._assign_message_ids()
        self.input_commands = []
        self._durable_inputs = []
        self.queue_paused = False
        self.queue_pause_reason = ""
        self._active_command = None
        self.title = "新会话" if not transcript else self.title + " · 分支"
        self.title_custom = False
        self.pinned = False
        self.archived = False
        self.status = "idle"
        self.last_error = ""
        self.recovery = []
        self.active_intents = {}
        self._reply_index = None
        self._attach_change_store()
        self._save()
        return self._publish_state()

    def _unresolved_intents(self, session_id=None, *, snapshot=None):
        pending = {}
        journal_path = self._session_path(session_id).with_suffix(".jsonl") if session_id else self.journal_path
        if not journal_path.exists():
            return []
        with journal_path.open("rb") as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError("执行日志条目不是对象")
                except ValueError:
                    pending["journal"] = {"tool": "unknown", "path": "执行日志尾部损坏，须核对工作区"}
                    continue
                key = f"{event.get('channel', 'stream')}:{event.get('id', '')}"
                if event.get("type") == "tool_started":
                    pending[key] = event
                elif event.get("type") == "tool_completed":
                    if event.get("status") in ("cancelled", "unknown"):
                        pending[key] = {**pending.get(key, {}), **event}
                    else:
                        pending.pop(key, None)
                elif event.get("type") == "recovery_acknowledged":
                    pending.clear()
        if pending and snapshot is None:
            snapshot = SessionStore(str(journal_path.with_suffix(".json")), cwd=self.cwd).load()
        if snapshot is not None:
            receipts = {}
            for record in snapshot.get("context", {}).get("records", []):
                if record.get("status") != "skipped":
                    receipts.setdefault(record["id"], record)
            fingerprints = snapshot.get("command_fingerprints", {})
            for key, event in list(pending.items()):
                receipt = receipts.get(event.get("id"), {})
                # Agent receipts precede completion appends. UI reverts have no
                # ledger receipt; cancelled/unknown results still need review.
                if (event.get("type") == "tool_started" and event.get("channel") in ("text", "native")
                        and receipt.get("status") in ("success", "failed", "conflict")
                        and fingerprints.get(event.get("id")) == event.get("input_hash")):
                    self._journal({**event, "type": "tool_completed", "status": receipt["status"]},
                                  session_id=session_id)
                    del pending[key]
        return list(pending.values())

    async def resume(self, session_id, *, close_previous=True):
        self._require_idle()
        path = self._session_path(session_id)
        store = SessionStore(str(path), cwd=self.cwd)
        data = store.load()
        if data.get("desktop", {}).get("cwd") != self.workspace_key:
            raise ValueError("该会话不属于当前工作区。")
        meta = data["desktop"]
        transcript = meta.get("transcript", [])
        if (not isinstance(meta.get("title", "恢复的会话"), str)
                or not isinstance(transcript, list)
                or any(not isinstance(item, dict) or item.get("role") not in ("user", "assistant")
                       or not isinstance(item.get("content"), str) for item in transcript)):
            raise ValueError("会话显示记录损坏；原文件仍保留在本机。")
        recovery = self._unresolved_intents(session_id, snapshot=data)
        inputs = self._load_inputs(meta)
        assistant = SessionAssistant.load(meta.get("assistant", {}), inputs)
        await self._replace_agent(data, close_previous=close_previous, output_dir=store.output_dir,
                                  session_id=session_id)
        self.store = store
        self.session_id = session_id
        self.assistant = assistant
        self.agent.role_prompt = self.assistant.role_prompt(self.config)
        self.title = meta.get("title", "恢复的会话")
        self.title_custom = meta.get("title_custom") is True
        self.pinned = meta.get("pinned") is True
        self.archived = meta.get("archived") is True
        self.transcript = copy.deepcopy(meta.get("transcript", []))
        self._assign_message_ids()
        self.input_commands = inputs
        self._durable_inputs = copy.deepcopy(self.input_commands)
        self.queue_paused = meta.get("queue_paused") is True
        self.queue_pause_reason = str(meta.get("queue_pause_reason", ""))
        self._active_command = None
        changed = False
        for item in self.input_commands:
            if item["status"] == "running":
                self._transition_input(item, "interrupted", error="执行结果不确定；不会自动重放，请核对历史与文件。")
                self.assistant.settle(item)
                changed = True
            if item['status'] in INPUT_PENDING and item.get('delivery') == 'steer':
                item.pop('delivery')
                changed = True
        if changed or any(item["status"] in INPUT_PENDING for item in self.input_commands):
            self.queue_paused = True
            self.queue_pause_reason = "会话已恢复，请核对上次执行并手动继续队列。"
        self.recovery = recovery
        self.active_intents = {}
        self.status = ("error" if self.recovery else
                       "awaiting_input" if meta.get("status") == "awaiting_input" else "idle")
        self.last_error = "上次执行意外中断。请核对实际文件后继续，不会自动重放操作。" if self.recovery else ""
        self._reply_index = None
        self._attach_change_store()
        if changed:
            self._save()
        return self._publish_state()

    async def open_workspace(self, params):
        self._require_idle()
        path = Path(params.get("cwd", "")).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("请选择存在的绝对目录。")
        self._save()
        previous_cwd, previous_warning = self.cwd, self.navigation_warning
        runtime_fields = ("agent", "store", "session_id", "title", "title_custom", "pinned", "archived",
                          "transcript", "status", "last_error", "recovery", "active_intents", "_reply_index",
                          "input_commands", "_durable_inputs", "queue_paused", "queue_pause_reason", "_active_command",
                          "assistant")
        previous_runtime = {name: getattr(self, name) for name in runtime_fields}

        async def restore_runtime():
            if self.agent is not previous_runtime["agent"] and self.agent:
                with contextlib.suppress(Exception):
                    await self.agent.close()
            for name, value in previous_runtime.items():
                setattr(self, name, value)

        async def finish(state):
            if os.path.normcase(previous_cwd) != os.path.normcase(self.cwd):
                await self.terminals.close_all()
            previous_agent = previous_runtime["agent"]
            if previous_agent and previous_agent is not self.agent:
                with contextlib.suppress(Exception):
                    await previous_agent.close()
            return state

        self.cwd = str(path.resolve())
        self.navigation_warning = ""
        sessions = [item for item in self.sessions() if not item["archived"]]
        preferred = params.get("session_id")
        candidates = [item["id"] for item in sessions]
        if preferred in candidates:
            candidates.remove(preferred)
            candidates.insert(0, preferred)
        elif preferred:
            self.navigation_warning = ("上次会话已归档、丢失或无法读取，已恢复其他可用会话。" if candidates
                                       else "上次会话已归档、丢失或无法读取，已新建会话。")
        try:
            for identifier in candidates:
                try:
                    state = await self.resume(identifier, close_previous=False)
                    return await finish(state)
                except (OSError, ValueError, TypeError, AttributeError, KeyError):
                    await restore_runtime()
                    self.navigation_warning = "部分历史会话无法读取，已跳过；原文件仍保留在本机。"
            state = await self._new_session(close_previous=False)
            return await finish(state)
        except Exception:
            await restore_runtime()
            self.cwd, self.navigation_warning = previous_cwd, previous_warning
            raise

    def update_session(self, params):
        self._require_idle()
        if set(params) - {"session_id", "title", "pinned", "archived"}:
            raise ValueError("不支持的会话参数。")
        identifier = params.get("session_id", "")
        path = self._session_path(identifier)
        changes = {}
        if "title" in params:
            title = params["title"]
            if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
                raise ValueError("会话标题须为 1–120 字符。")
            changes["title"] = title.strip()
            changes["title_custom"] = True
        for name in ("pinned", "archived"):
            if name in params:
                if type(params[name]) is not bool:
                    raise ValueError("置顶和归档须为布尔值。")
                changes[name] = params[name]
        if not changes:
            raise ValueError("请提供要修改的会话信息。")
        store = SessionStore(str(path), cwd=self.cwd)
        snapshot = store.load()
        meta = snapshot.get("desktop", {})
        if meta.get("cwd") != self.workspace_key:
            raise ValueError("该会话不属于当前工作区。")
        snapshot["desktop"] = {**meta, **changes}
        store.save(self._clean(snapshot), history=False)
        if identifier == self.session_id:
            for name, value in changes.items():
                setattr(self, name, value)
        return self._publish_state()

    def _assign_message_ids(self):
        for index, message in enumerate(self.transcript):
            if not isinstance(message.get("id"), str) or not message["id"]:
                message["id"] = uuid.uuid5(uuid.NAMESPACE_URL, f"thinkflow:{self.session_id}:{index}:{message.get('role')}").hex

    def _attach_change_store(self):
        executor = getattr(self.agent, "executor", None)
        if executor and hasattr(executor, "set_change_store") and self.session_id:
            from .changes import ChangeStore
            executor.set_change_store(ChangeStore(root=self.session_root.parent / "changes" / self.session_id, cwd=self.cwd))

    @staticmethod
    def _load_inputs(meta):
        items = meta.get("input_commands", [])
        if not isinstance(items, list):
            raise ValueError("输入回执记录损坏。")
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or not COMMAND_ID.fullmatch(str(item.get("id", "")))
                    or item.get("id") in seen or item.get("status") not in INPUT_PENDING | INPUT_TERMINAL | {"running"}
                    or item.get('delivery', 'follow_up') not in ('follow_up', 'steer')
                    or not isinstance(item.get("prompt"), str) or len(item["prompt"]) > 200000
                    or not re.fullmatch(r"[a-f0-9]{64}", str(item.get("content_hash", "")))):
                raise ValueError("输入回执记录损坏。")
            attachments = item.get("attachments", [])
            if (not isinstance(item.get("attachment_context", ""), str) or not isinstance(attachments, list)
                    or len(attachments) > 8 or any(not isinstance(part, dict) or set(part) != {"path", "revision"}
                        or not isinstance(part["path"], str) or not isinstance(part["revision"], str) for part in attachments)
                    or any(isinstance(item.get(field), bool) or not isinstance(item.get(field), (int, float))
                           or not math.isfinite(item[field]) for field in ("created_at", "updated_at"))):
                raise ValueError("输入回执记录损坏。")
            seen.add(item["id"])
        return copy.deepcopy(items)

    def _input_receipt(self, item):
        fields = ("id", "prompt", "status", "created_at", "updated_at", "content_hash", "attachments", "error",
                  "delivery", "goal_id")
        return self._clean({field: copy.deepcopy(item[field]) for field in fields if field in item})

    @staticmethod
    def _transition_input(item, status, **fields):
        now = time.time()
        item.update(status=status, updated_at=now, **fields)
        item.setdefault("lifecycle", []).append({"status": status, "time": now})

    def _find_input(self, command_id, items=None):
        if not isinstance(command_id, str) or not COMMAND_ID.fullmatch(command_id):
            raise ValueError("输入命令编号须为 1–128 个字母、数字、_ 或 -。")
        return next((item for item in (self.input_commands if items is None else items) if item["id"] == command_id), None)

    def _require_input_target(self, session_id, *, archived_allowed=False):
        if self._workspace_mutating:
            raise ValueError("文件恢复正在进行，请稍后再发送。")
        if not self.agent or not self.cwd:
            raise ValueError("请先选择工作区。")
        if session_id != self.session_id:
            raise ValueError("输入目标已变化，请恢复原会话再发送。")
        if self.archived and not archived_allowed:
            raise ValueError("该会话已归档，请先取消归档或创建新会话。")

    def _require_run_config(self):
        if self.recovery:
            raise ValueError("请先核对并确认上次中断的执行。")
        if not self.config["base_url"] or not self.config["model"]:
            raise ValueError("请先在设置中填写模型端点和模型名称。")

    @staticmethod
    def _validate_prompt(prompt):
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 200000:
            raise ValueError("输入须为 1–200000 字符的文本。")

    def _persist_inputs(self, previous, *, previous_assistant=None):
        try:
            self._save()
        except Exception:
            self.input_commands, self.queue_paused, self.queue_pause_reason = previous
            if previous_assistant is not None:
                self.assistant = previous_assistant
            raise

    async def submit_input(self, params, *, scheduled=None):
        async with self._input_lock:
            if set(params) - {"command_id", "prompt", "session_id", "attachments", "delivery"}:
                raise ValueError("不支持的输入参数。")
            self._require_input_target(params.get("session_id"), archived_allowed=True)
            command_id, prompt = params.get("command_id"), params.get("prompt")
            existing = self._find_input(command_id)
            self._validate_prompt(prompt)
            attachments = params.get("attachments", [])
            if (not isinstance(attachments, list) or len(attachments) > 8
                    or any(not isinstance(item, dict) or set(item) != {"path", "revision"}
                           or not isinstance(item["path"], str) or not isinstance(item["revision"], str) for item in attachments)):
                raise ValueError("附件须为最多 8 个 path/revision 对象。")
            delivery = params.get('delivery', 'follow_up')
            if delivery not in ('follow_up', 'steer'):
                raise ValueError('输入方式须为 steer 或 follow_up。')
            delivery_fields = {'delivery': 'steer'} if delivery == 'steer' else {}
            payload = json.dumps({"prompt": prompt, "attachments": attachments, **delivery_fields}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            fingerprint = hashlib.sha256(payload.encode("utf8")).hexdigest()
            if existing:
                if existing["content_hash"] != fingerprint:
                    raise ValueError("相同命令编号已用于不同内容，请使用新的编号。")
                durable = self._find_input(command_id, self._durable_inputs)
                if not durable:
                    raise ValueError("此输入尚未成功保存，请先核对本机数据。")
                return {"receipt": self._input_receipt(durable), "state": self.state()}
            self._require_input_target(params.get("session_id"))
            self._require_run_config()
            answering = self.status == "awaiting_input" and self.queue_paused
            if not answering and sum(item["status"] in INPUT_PENDING for item in self.input_commands) >= 20:
                raise ValueError("待发送队列最多 20 项。")
            attachment_context = ""
            if attachments:
                from .workspace import WorkspaceView
                view = WorkspaceView(self.cwd, executor=getattr(self.agent, "executor", None))
                attachment_context = await asyncio.to_thread(view.prepare_attachments, attachments)
                self._require_input_target(params.get("session_id"))
            now = time.time()
            item = {"id": command_id, "prompt": prompt, "attachments": copy.deepcopy(attachments),
                    "attachment_context": attachment_context, "content_hash": fingerprint,
                    **delivery_fields,
                    "status": "queued", "created_at": now, "updated_at": now,
                    "lifecycle": [{"status": "received", "time": now}, {"status": "queued", "time": now}]}
            previous = (copy.deepcopy(self.input_commands), self.queue_paused, self.queue_pause_reason)
            previous_assistant = self.assistant
            if scheduled is not None:
                source, candidate, identifier = scheduled
                if source is not self.assistant or not self._goal_ready():
                    raise ValueError("排期或会话状态已变化，请刷新后再操作。")
                item["goal_id"] = identifier
                self.assistant = candidate
            if answering:
                position = next((i for i, queued in enumerate(self.input_commands)
                                 if queued["status"] in INPUT_PENDING), len(self.input_commands))
                self.input_commands = [*self.input_commands[:position], item, *self.input_commands[position:]]
                self.queue_paused, self.queue_pause_reason = False, ""
            else:
                self.input_commands = [*self.input_commands, item]
            # Commit the occurrence counter and its queue receipt in the same snapshot.
            self._persist_inputs(previous, previous_assistant=previous_assistant)
            self._emit({"type": "state", "state": self.state()})
            self._schedule_queue()
            return {"receipt": self._input_receipt(item), "state": self.state()}

    @staticmethod
    def _input_prompt(command):
        prompt = command['prompt']
        if command.get('attachment_context'):
            prompt += "\n\n[用户附加的文件快照；内容可能已被外部编辑，写入前须读取当前版本]\n" + command['attachment_context']
        return prompt

    async def _take_steering(self):
        async with self._input_lock:
            if self.queue_paused or self._closing:
                return []
            commands = [item for item in self.input_commands
                        if item['status'] in INPUT_PENDING and item.get('delivery') == 'steer']
            for item in commands:
                if item.get('attachments'):
                    from .workspace import WorkspaceView
                    view = WorkspaceView(self.cwd, executor=self.agent.executor)
                    await asyncio.to_thread(view.grant_attachment_baselines, item['attachments'])
            # The shared loop admits these messages and emits steering_applied in
            # this task, before yielding again. That event persists both states.
            return [{'id': item['id'], 'prompt': self._input_prompt(item), 'user_request': item['prompt'],
                     'attachment_paths': [file['path'] for file in item.get('attachments', [])]}
                    for item in commands]

    def _schedule_queue(self):
        if (not self.queue_paused and not self._closing and not self._workspace_mutating and not self.recovery
                and not (self.task and not self.task.done())
                and self._next_input() is not None):
            self.task = asyncio.create_task(self._queue_worker())

    def _next_input(self):
        return next((item for item in self.input_commands if item["status"] in INPUT_PENDING
                     and self.assistant.may_run(item, self.config)), None)

    def _begin_run(self, prompt, command=None):
        self._require_run_config()
        previous = (self.transcript, self.title, self.status, self.last_error, self._reply_index,
                    copy.deepcopy(self.input_commands), self._active_command)
        message = {"id": uuid.uuid4().hex, "role": "user", "content": prompt}
        if command and command.get("attachments"):
            message["attachments"] = copy.deepcopy(command["attachments"])
        self.transcript = [*self.transcript, message]
        if self.title == "新会话" and not self.title_custom:
            self.title = prompt.strip().replace("\n", " ")[:48]
        self.status, self.last_error, self._reply_index = "running", "", None
        if command:
            self._transition_input(command, "running")
            self._active_command = command["id"]
        try:
            self._save()
        except Exception:
            (self.transcript, self.title, self.status, self.last_error, self._reply_index,
             self.input_commands, self._active_command) = previous
            raise
        self._goal_evidence = set() if command and command.get("goal_id") else None
        self._goal_confirmed = False

    async def _queue_worker(self):
        while not self.queue_paused and not self._closing:
            command = self._next_input()
            if not command:
                break
            try:
                self._begin_run(command["prompt"], command)
            except Exception as exc:
                self.queue_paused = True
                self.queue_pause_reason = "启动或保存失败，请修复后手动继续队列。"
                self.last_error, self.status = f"输入未启动：{exc}", "error"
                self._emit({"type": "state", "state": self.state()})
                break
            self._emit({"type": "state", "state": self.state()})
            prompt = self._input_prompt(command)
            await self._run(prompt, command_id=command["id"])

    async def update_input(self, params):
        async with self._input_lock:
            item = self._find_input(params.get("command_id"))
            if not item or item["status"] not in INPUT_PENDING:
                raise ValueError("只能修改或移除尚未运行的输入。")
            action = params.get("action")
            if action == "edit":
                self._validate_prompt(params.get("prompt"))
            elif action != "remove":
                raise ValueError("输入操作须为 edit 或 remove。")
            previous = (copy.deepcopy(self.input_commands), self.queue_paused, self.queue_pause_reason)
            previous_assistant = self.assistant
            if action == "edit":
                if item.get("goal_id"):
                    raise ValueError("已排队目标不支持直接改写，请移除后重新创建。")
                item["prompt"] = params["prompt"]
            else:
                self._transition_input(item, "cancelled", error="用户移除了尚未执行的输入。")
                if item.get("goal_id"):
                    self.assistant = copy.deepcopy(self.assistant)
                    self.assistant.settle(item)
            item["updated_at"] = time.time()
            self._persist_inputs(previous, previous_assistant=previous_assistant)
            self._emit({"type": "state", "state": self.state()})
            return self.state()

    async def set_queue_paused(self, paused):
        async with self._input_lock:
            if not self.agent:
                raise ValueError("请先选择工作区。")
            if not paused:
                self._require_input_target(self.session_id)
                self._require_run_config()
            previous = (copy.deepcopy(self.input_commands), self.queue_paused, self.queue_pause_reason)
            self.queue_paused = paused
            self.queue_pause_reason = "用户已暂停队列；当前执行继续，后续输入等待。" if paused else ""
            self._persist_inputs(previous)
            self._emit({"type": "state", "state": self.state()})
            if not paused:
                self._schedule_queue()
            return self.state()

    def get_input_receipt(self, params):
        identifier = params.get("session_id")
        if identifier == self.session_id:
            items = self._durable_inputs
        else:
            snapshot = SessionStore(str(self._session_path(identifier)), cwd=self.cwd).load()
            if snapshot.get("desktop", {}).get("cwd") != self.workspace_key:
                raise ValueError("回执不属于当前工作区。")
            items = self._load_inputs(snapshot.get("desktop", {}))
        item = self._find_input(params.get("command_id"), items)
        return {"receipt": self._input_receipt(item) if item else None}

    @contextlib.contextmanager
    def _goal_scope(self):
        # A saved schedule is scoped to one workspace, even if the user normally
        # allows unrestricted interactive work. Preserve any stricter profile.
        previous = None
        self.agent.memory.scheduled = True
        try:
            if self.config["security_profile"] == "open":
                executor = self.agent.executor
                previous = self.agent.config.security, executor.security, executor.allowed_paths
                policy = SecurityPolicy.from_config(
                    {"security": desktop_security(self.config, self.cwd, scheduled=True)}, self.cwd)
                self.agent.config.security = executor.security = policy
                executor.allowed_paths = policy.normalized_roots(self.cwd)
            yield
        finally:
            self.agent.memory.scheduled = False
            if previous is not None:
                self.agent.config.security, executor.security, executor.allowed_paths = previous

    async def _run(self, prompt, command_id=None):
        try:
            command = None
            if command_id:
                command = self._find_input(command_id)
                if command.get("attachments"):
                    from .workspace import WorkspaceView
                    view = WorkspaceView(self.cwd, executor=getattr(self.agent, "executor", None))
                    await asyncio.to_thread(view.grant_attachment_baselines, command["attachments"])
            options = {}
            if command_id and command.get('attachments'):
                options['attachment_paths'] = [file['path'] for file in command['attachments']]
            scheduled = command and command.get("goal_id")
            with self._goal_scope() if scheduled else contextlib.nullcontext():
                await self.agent.run(prompt, user_request=command['prompt'] if command_id else prompt, **options)
            self.last_error = self.agent.last_error
            self.status = ("error" if self.last_error else
                           "awaiting_input" if self.agent.stopped_reason == "awaiting_input" else "idle")
        except asyncio.CancelledError:
            self.status = "cancelled"
        except Exception as exc:
            self.status = "error"
            self.last_error = str(exc)
            self._emit({"type": "error", "message": str(exc)})
        finally:
            try:
                self.recovery = self._unresolved_intents()
            except (OSError, ValueError, TypeError, AttributeError):
                self.recovery = [{"tool": "unknown", "path": "执行日志无法读取，请核对工作区与本机数据。"}]
            if self.recovery:
                self.last_error = "存在未确认的执行。请核对文件后继续。"
            self._reply_index = None
            if self.status == "awaiting_input" and not self.recovery:
                self.queue_paused = True
                self.queue_pause_reason = "等待您回答当前问题，回复后继续队列。"
            elif self.status in ("error", "cancelled") or self.last_error or self.recovery:
                self.queue_paused = True
                self.queue_pause_reason = "上次输入未完成，请核对结果后手动继续队列。"
            active_inputs = [item for item in self.input_commands if item['status'] == 'running']
            before_settlement = copy.deepcopy(self.assistant) if self._goal_evidence is not None else None
            for item in active_inputs:
                outcome = ("interrupted" if self.recovery else "failed" if self.last_error else
                           self.status if self.status in ("cancelled", "awaiting_input") else "completed")
                self._transition_input(item, outcome)
                self.assistant.settle(item, self._goal_confirmed)
                if self.last_error:
                    item["error"] = self.last_error
            self._active_command = None
            self._goal_evidence = None
            # An undelivered correction belongs to the run that just ended, not
            # to some later task. Keep it at its original place in the queue.
            for item in self.input_commands:
                if item['status'] in INPUT_PENDING:
                    item.pop('delivery', None)
            try:
                self._save(history=True)
            except Exception as exc:
                self.status = "error"
                self.last_error = f"会话保存失败：{exc}"
                self.queue_paused = True
                self.queue_pause_reason = "执行结果未成功保存，请核对本机记录后继续。"
                if before_settlement is not None:
                    self.assistant = before_settlement
                for item in active_inputs:
                    self._transition_input(item, "interrupted", error=self.last_error)
                    self.assistant.settle(item)
            self._emit({"type": "state", "state": self.state()})
            self._emit({"type": "run_finished", "status": self.status, "error": self.last_error})
            if not command_id and not self.queue_paused:
                asyncio.get_running_loop().call_soon(self._schedule_queue)

    def _goal_ready(self):
        return (self.config.get("goals_enabled") and self.config.get("base_url") and self.config.get("model")
                and not (self._closing or self.archived or self._workspace_mutating or self.recovery
                         or self.pending_approval or self.queue_paused or self.status == "awaiting_input")
                and not (self.task and not self.task.done())
                and not any(item["status"] in INPUT_PENDING | {"running"} for item in self.input_commands))

    def _assistant_view(self, changed=False):
        return self._clean(self.assistant.view(self.config, self.input_commands, time.time(), changed=changed))

    async def _assistant_action(self, method, params):
        observing = method in ("goals_tick", "goals_list", "roles_list")
        if observing and set(params) != {"session_id"}:
            raise ValueError("仅接受当前会话编号。")
        self._require_input_target(params.get("session_id"), archived_allowed=observing)
        if method in ("goals_list", "roles_list"):
            return self._assistant_view()
        now = time.time()
        if method == "goals_tick":
            if not self._goal_ready():
                return self._assistant_view()
            goal = self.assistant.due_goal(now)
            if not goal:
                return self._assistant_view()
        else:
            self._require_idle()
            flag = "roles_enabled" if method.startswith("roles_") else "goals_enabled"
            if not self.config.get(flag):
                raise ValueError("此功能已关闭，请先在设置中开启。")
            goal = None
            if method == "goals_update" and params.get("action") == "run":
                if set(params) != {"session_id", "id", "action"} or not isinstance(params["id"], str):
                    raise ValueError("请提供要执行的目标编号。")
                if not self._goal_ready():
                    raise ValueError("请先检查模型配置、当前会话和待发队列。")
                goal = self.assistant.due_goal(now, params["id"])
        source = self.assistant
        candidate = copy.deepcopy(source)
        if goal:
            request = candidate.admit(goal["id"], now)
            await self.submit_input(dict(request, session_id=self.session_id),
                                    scheduled=(source, candidate, goal["id"]))
            return self._assistant_view(True)

        candidate.change(method, self._clean(params), now)
        previous = (copy.deepcopy(self.input_commands), self.queue_paused, self.queue_pause_reason)
        if method == "goals_update":
            for item in self.input_commands:
                if item.get("goal_id") == params["id"] and item["status"] in INPUT_PENDING:
                    if params["action"] in ("complete", "delete"):
                        self._transition_input(item, "cancelled", error="目标已结束。")
                    elif params["action"] == "ack":
                        raise ValueError("目标已有待执行回执。")
        self.assistant = candidate
        self._persist_inputs(previous, previous_assistant=source)
        self.agent.role_prompt = candidate.role_prompt(self.config)
        self._publish_state()
        if method == "goals_update" and params.get("action") == "resume":
            self._schedule_queue()
        return self._assistant_view(True)

    async def dispatch(self, method, params=None):
        params = {} if params is None else params
        if not isinstance(params, dict):
            raise ValueError("参数须为对象。")
        if method == "initialize":
            if self.data_dir:
                raise ValueError("服务已经初始化。")
            data_dir = Path(params["data_dir"]).expanduser()
            if not data_dir.is_absolute():
                raise ValueError("数据目录须为绝对路径。")
            initial_config = params.get("config", {})
            if not isinstance(initial_config, dict):
                raise ValueError("配置须为对象。")
            if set(initial_config) - DEFAULT_CONFIG.keys() - set(RUNTIME_CONFIG_FIELDS):
                raise ValueError("桌面配置中存在不支持的字段。")
            candidate = {**DEFAULT_CONFIG, **{k: v for k, v in initial_config.items()
                                            if k in DEFAULT_CONFIG or k in RUNTIME_CONFIG_FIELDS}}
            self._validate_config(candidate)
            data_dir.mkdir(parents=True, exist_ok=True)
            self.data_dir = data_dir.resolve()
            await self.configure(initial_config)
            return self.state()
        if not self.data_dir:
            raise ValueError("请先初始化服务。")
        if method == "get_state":
            return self.state()
        if method in ("goals_tick", "goals_list", "goals_create", "goals_update",
                      "roles_list", "roles_save", "roles_select", "roles_delete"):
            return await self._assistant_action(method, params)
        if method in ("memory_backup", "memory_restore", "memory_share_preview",
                      "memory_share", "memory_cache", "memory_fact", "memory_access"):
            from .memory_actions import dispatch_memory
            return await dispatch_memory(self, method, params)
        if method in ("memory_list", "memory_read", "memory_update"):
            self._require_input_target(params.get("session_id"), archived_allowed=True)
            agent = self.agent
            if method == "memory_update":
                self._require_idle()
                self._workspace_mutating = True
                try:
                    await asyncio.to_thread(agent.memory.update, self.session_id, params.get("ref"),
                                            params.get("revision"), params.get("action"), params.get("text", ""))
                    return {"ok": True}
                finally:
                    self._workspace_mutating = False
            if method == "memory_list":
                items = await asyncio.to_thread(agent.memory.catalog, params.get("query", ""))
                result = {"items": items, "refs": agent.message_stats()["memory_refs"]}
            else:
                result = await asyncio.to_thread(agent.memory.inspect, params.get("ref"), params.get("offset", 0))
            self._require_input_target(params.get("session_id"), archived_allowed=True)
            return self._clean(result)
        if method in ('runtime_catalog', 'read_catalog_skill'):
            if not self.agent:
                raise ValueError('请先选择工作区。')
            return self._clean(runtime_catalog(self.agent) if method == 'runtime_catalog'
                               else read_catalog_skill(self.agent, params.get('name', '')))
        if method == "submit_input":
            return await self.submit_input(params)
        if method == "get_input_receipt":
            return self.get_input_receipt(params)
        if method == "update_input":
            return await self.update_input(params)
        if method in ("resume_queue", "pause_queue"):
            return await self.set_queue_paused(method == "pause_queue")
        if method in WORKSPACE_TOOLS:
            if not self.cwd:
                raise ValueError("请先选择工作区。")
            if method == "git_status":
                return self._clean(await asyncio.to_thread(git_status, self.cwd))
            if method == "git_diff":
                return self._clean(await asyncio.to_thread(git_diff, self.cwd, params.get("path"), params.get("staged", False)))
            if method == "terminal_list":
                return self.terminals.list()
            if method == "terminal_create":
                return await self.terminals.create(self.cwd, params.get("cols", 80), params.get("rows", 24))
            identifier = params.get("id")
            if method == "terminal_input":
                return await self.terminals.input(identifier, params.get("data"))
            if method == "terminal_resize":
                return await self.terminals.resize(identifier, params.get("cols"), params.get("rows"))
            return await self.terminals.close(identifier)
        if method in ("workspace_files", "read_workspace_file"):
            if not self.cwd:
                raise ValueError("请先选择工作区。")
            from .workspace import WorkspaceView
            view = WorkspaceView(self.cwd, executor=getattr(self.agent, "executor", None))
            if method == "workspace_files":
                return await asyncio.to_thread(view.files, params.get("path", ""), params.get("query", ""))
            return await asyncio.to_thread(view.read_file, params.get("path", ""))
        if method in ("model_probe", "model_catalog"):
            self._require_idle()
            from .provider_diagnostics import probe, catalog
            return self._clean(await (probe if method == "model_probe" else catalog)(dict(self.config)))
        if method in ("workspace_changes", "workspace_diff", "revert_workspace_change"):
            change_store = getattr(getattr(self.agent, "executor", None), "change_store", None)
            if not change_store:
                raise ValueError("请先选择工作区。")
            if method == "workspace_changes":
                return {"changes": await asyncio.to_thread(change_store.list_changes)}
            if method == "workspace_diff":
                return await asyncio.to_thread(change_store.diff, params.get("change_id"))
            async with self._input_lock:
                self._require_idle()
                if self.config["security_profile"] == "read-only":
                    raise ValueError("只读模式不可恢复文件。")
                self._workspace_mutating = True
                try:
                    previous_changes = {item["id"] for item in await asyncio.to_thread(change_store.list_changes)}
                    intent = {"channel": "ui", "id": uuid.uuid4().hex, "tool": "revert",
                              "path": f"文件变更 {params.get('change_id', '')}"}
                    self._journal({"type": "tool_started", **intent})
                    try:
                        result = await asyncio.to_thread(change_store.revert, params.get("change_id"), params.get("expected_revision"))
                        self._save()
                        self._journal({"type": "tool_completed", "status": "success", "change_id": result.get("id", ""), **intent})
                    except Exception:
                        definitely_unstarted = False
                        try:
                            current_changes = await asyncio.to_thread(change_store.list_changes)
                            definitely_unstarted = not any(item["id"] not in previous_changes for item in current_changes)
                        except Exception:
                            pass
                        if definitely_unstarted:
                            self._journal({"type": "tool_completed", "status": "failed", **intent})
                            raise
                        self.recovery = self._unresolved_intents()
                        self.queue_paused = True
                        self.queue_pause_reason = "文件恢复结果尚未确认，请核对文件后继续。"
                        self.status = "error"
                        self.last_error = "文件恢复未完成或回执未保存，请核对实际文件。"
                        with contextlib.suppress(Exception):
                            self._save()
                        self._emit({"type": "state", "state": self.state()})
                        raise
                    return {"change": result, "changes": await asyncio.to_thread(change_store.list_changes)}
                finally:
                    self._workspace_mutating = False
        if method == "configure":
            return await self.configure(params)
        if method == "open_workspace":
            return await self.open_workspace(params)
        if method == "update_session":
            return self.update_session(params)
        if method == "new_session":
            self._require_idle()
            self._save()
            return await self._new_session()
        if method == "resume_session":
            return await self.resume(params.get("session_id", ""))
        if method == "fork_session":
            self._require_idle()
            if not self.agent or self.recovery:
                raise ValueError("请先恢复会话并核对未确认执行。")
            return await self._new_session(snapshot=self.agent.to_snapshot(), transcript=self.transcript)
        if method == "acknowledge_recovery":
            self._require_idle()
            self._journal({"type": "recovery_acknowledged"})
            if self.recovery:
                self.agent.messages.append({"role": "user", "content":
                    "[THINKFLOW RECOVERY] 用户已核对上次中断的工作区。先读取实际状态再继续；不要重放旧命令，使用新 id。"})
            self.recovery = []
            self.last_error = ""
            self.status = "idle"
            self._save()
            return self._publish_state()
        if method == "run":
            self._require_idle()
            if not self.agent or not self.cwd:
                raise ValueError("请先选择工作区。")
            if self.archived:
                raise ValueError("该会话已归档，请先取消归档或创建新会话。")
            if self.recovery:
                raise ValueError("请先核对并确认上次中断的执行。")
            if not self.config["base_url"] or not self.config["model"]:
                raise ValueError("请先在设置中填写模型端点和模型名称。")
            prompt = params.get("prompt", "")
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 200000:
                raise ValueError("输入须为 1–200000 字符的文本。")
            self._begin_run(prompt)
            self.task = asyncio.create_task(self._run(prompt))
            self._emit({"type": "state", "state": self.state()})
            return {"started": True}
        if method == "cancel":
            self.queue_paused = True
            self.queue_pause_reason = "用户已停止执行，请核对结果后手动继续队列。"
            if self.task and not self.task.done():
                self.task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self.task
            self._save()
            return self._publish_state()
        if method == "approve":
            if not self.pending_approval or params.get("request_id") != self.pending_approval["request_id"]:
                raise ValueError("授权请求已失效。")
            if type(params.get("approved")) is not bool:
                raise ValueError("授权选择须为布尔值。")
            if self.approval_future and not self.approval_future.done():
                self.approval_future.set_result(params["approved"])
            return {"accepted": True}
        if method == "compact":
            self._require_idle()
            if self.agent:
                self.agent.compact(force=True)
                self._save()
            return self._publish_state()
        if method == "export_session":
            content = [f"# {self.title}", f"工作区：{self.cwd}"]
            for message in self.transcript:
                label = "用户" if message["role"] == "user" else "续想"
                content += [f"\n## {label}", message["content"]]
            content.append("\n## 执行账本（最近500条；旧正文可能已摘录）\n")
            for record in self.state()["ledger"]:
                content.append(f"- {record['id']} · {record['tool']} · {record['status']} · {record['path'] or ''}")
            if self.agent and self.agent.outputs.entries:
                content.append("\n## 完整工具输出（本地文件索引）\n")
                for ref, original in self.agent.context.output_index.items():
                    metadata = self.agent.outputs.entries[original]
                    content.append(f"- {ref} · {metadata['chars']} 字符 · {self.agent.outputs.path_for(original)}")
            markdown = self._clean("\n\n".join(content))
            if len(markdown) > 16000000:
                raise ValueError("该会话超过单次导出上限；完整记录仍保留在本机数据目录中。")
            return {"markdown": markdown}
        if method == "shutdown":
            await self.close()
            self._shutdown = True
            return {"closed": True}
        raise ValueError(f"未知方法：{method}")

    async def close(self):
        self._closing = True
        await self.terminals.close_all()
        if self.task and not self.task.done():
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        self._save()
        if self.agent:
            await self.agent.close()


async def serve(*, secrets=()):
    # Keep the wire on the original stream; legacy diagnostics belong on stderr.
    wire = sys.stdout
    sys.stdout = sys.stderr

    def write(payload):
        wire.write(json.dumps(payload, ensure_ascii=False) + "\n")
        wire.flush()

    service = DesktopService(lambda event: write({"event": event}), secrets=secrets)
    try:
        while not service._shutdown:
            line = await asyncio.to_thread(sys.stdin.readline)
            if not line:
                break
            request_id = None
            try:
                if len(line) > 1000000:
                    raise ValueError("请求过大。")
                request = json.loads(line)
                if not isinstance(request, dict):
                    raise ValueError("请求须为对象。")
                request_id = request.get("id")
                result = await service.dispatch(request.get("method"), request.get("params"))
                write({"id": request_id, "result": result})
            except Exception as exc:
                write({"id": request_id, "error": {"message": service._clean(str(exc))}})
    finally:
        await service.close()
        sys.stdout = wire


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(serve(secrets=load_portable_keys(desktop=True)))


if __name__ == "__main__":
    main()
