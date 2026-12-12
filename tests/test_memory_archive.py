"""Typed memory opt-ins, append-only backup/restore and selected sharing, offline."""
import datetime
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from src.agent_loop import AgentConfig, AgentLoop
from src.changes import content_revision
from src.memory_archive import backup, restore, share, share_preview
from src.memory_inject import MemoryConfig, MemoryStore
from src.memory_review import Review, _encode
from src.memory_sediment import (append_record, get_entry, get_facts, iter_archive,
                                 iter_entries, remember, workspace_id)
from src.provider import ProviderConfig
from src.security import SecurityPolicy
from test_stream_state import Wire


class TypedMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="tf-archive-")))
        self.home = self.root / "home"
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(self.home)}))
        self.cwd = self.root / "work"
        self.target = self.root / "target"
        self.cwd.mkdir()
        self.target.mkdir()
        self.config = MemoryConfig(facts=True, semantic=True, conversations=True, failures=True)
        self.store = MemoryStore(self.config, self.cwd, redact=SecurityPolicy().redact_text)
        self.backups = self.cwd / ".thinkflow" / "backups"

    def save(self, text="local note", store=None):
        return remember(store or self.store, "editor", "manual", 0, "fact", text, "user")

    async def script(self, config, answers, protocol="openai", *, contribute=True, scheduled=False, steering=None):
        agent = AgentLoop(AgentConfig(cwd=str(self.cwd), memory=config, provider=ProviderConfig(
            format=protocol, model="fixture", api_key="masked-key", enable_native_tools=False, max_tokens=1024)),
            event_sink=lambda _: None, steering_source=steering)
        self.addAsyncCleanup(agent.close)
        await agent.client.aclose()
        agent.memory.set_access({"use": True, "contribute": contribute})
        agent.memory.scheduled = scheduled
        replies = iter(answers)
        agent.client = httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(
            lambda req: httpx.Response(200, stream=Wire([next(replies)], protocol))))
        await agent.run("my question masked-key\nattachment-private", user_request="my question masked-key",
                        attachment_paths=["private"])
        self.assertEqual(agent.stopped_reason, "completed")
        return agent

    async def test_dialogue_is_one_visible_exchange_without_attachments_or_tool_body(self):
        (self.cwd / "input").write_bytes(b"tool-private")
        for protocol in ("openai", "anthropic"):
            config = MemoryConfig(auto_sediment=False, conversations=True)
            agent = await self.script(config, [
                'intermediate<tf-read id="1" path="input" />',
                f'<tf-write id="2" path="{protocol}">body-private</tf-write>Answer masked-key.'], protocol)
            entry, = [r for r in iter_archive(self.cwd, config) if r["session_id"] == agent.session_id]
            self.assertEqual(entry["kind"], "dialogue")
            self.assertEqual(entry["user"], "my question [REDACTED]")
            self.assertEqual(entry["assistant"], "Answer [REDACTED].")
            self.assertIn("Answer [REDACTED]", agent.memory.recall(entry["ref"]))
            for forbidden in ("masked-key", "private", "intermediate", "tf-write"):
                self.assertNotIn(forbidden, str(entry))

    async def test_failure_with_no_writes_retains_receipt_and_process_status_only(self):
        config = MemoryConfig(auto_sediment=False, failures=True)
        agent = await self.script(config, ['<tf-read id="1" path="missing" />', "No file."])
        entry, = iter_entries(self.cwd, config)
        failure, = entry["failures"]
        self.assertEqual((failure["id"], failure["tool"], failure["status"]), ("1", "read", "failed"))
        self.assertIn("missing", failure["reason"])
        self.assertNotIn(str(self.cwd), failure["reason"])
        agent.events.emit("turn_started")
        agent.events.emit("tool_completed", tool="python", id="2", error="private stderr",
                          status="failed", exit_code=12, cmd="private command")
        agent.events.emit("tool_completed", tool="read", id="3", status="skipped")
        agent.events.emit("turn_finished", error="", failed=True)
        latest = next(iter_entries(self.cwd, config))
        self.assertEqual(latest["failures"], [dict(tool="python", id="2", status="failed", reason="exit_code=12")])
        self.assertNotIn("private", str(latest))

    async def test_session_can_stop_all_automatic_writes_but_still_manage_manual_facts(self):
        agent = await self.script(self.config, ['<tf-read id="1" path="missing" />',
                                               '<tf-touch id="2" path="newfile" />Done.'], contribute=False)
        self.assertTrue((self.cwd / "newfile").exists())
        self.assertEqual(list(iter_archive(self.cwd, self.config)), [])
        with self.assertRaisesRegex(ValueError, "贡献"):
            remember(agent.memory, agent.session_id, "request:1", 2, "fact", "model")
        self.assertTrue(self.save(store=agent.memory))

    async def test_scheduled_task_is_not_a_user_exchange(self):
        await self.script(self.config, ["automated result"], scheduled=True)
        self.assertEqual(list(iter_archive(self.cwd, self.config)), [])

    async def test_steering_preserves_all_user_messages_and_one_final_answer(self):
        pending = [dict(prompt="amendment\nprivate snapshot", user_request="amendment"), dict(prompt="last")]

        async def take():
            batch, pending[:] = list(pending), []
            return batch

        agent = await self.script(self.config, ["progress", "final answer"], steering=take)
        entry, = iter_archive(self.cwd, self.config)
        self.assertEqual(entry["earlier"], [{"request": "request:1", "user": "my question [REDACTED]"},
                                             {"request": "request:2", "user": "amendment"}])
        self.assertEqual((entry["request"], entry["user"]), ("request:3", "last"))
        self.assertEqual(str(entry).count("final answer"), 1)
        self.assertNotIn("private", str(entry))
        self.assertIn("my question", agent.memory.recall(entry["ref"]))

    async def test_opt_ins_are_independent_temporary_mode_stops_all_access(self):
        await self.script(MemoryConfig(), ['<tf-read id="1" path="missing" />', "Done."])
        self.assertFalse((self.home / "memory").exists())
        refs = [
            self.save(),
            remember(self.store, "source", "request:2", 5, "preference", "Use Chinese", "request:2"),
            remember(self.store, "source", "request:2", 5, "summary", '{"decision":"kept"}', "request:2"),
            append_record(self.cwd, self.config, "source", "request:2", 5, kind="dialogue", user="q", assistant="a"),
            append_record(self.cwd, self.config, "source", "request:2", 5, kind="failure",
                          failures=[dict(tool="read", id="1", status="failed", reason="missing")])]
        self.assertEqual([r["ref"] for r in iter_entries(self.cwd, self.config)], refs[::-1])
        for blocked in (MemoryConfig(), MemoryConfig(enabled=False), self.config):
            blocked.temporary = blocked is self.config
            self.assertEqual(list(iter_archive(self.cwd, blocked)), [])
            self.assertEqual(list(iter_entries(self.cwd, blocked)), [])
            for ref in refs:
                with self.assertRaises(ValueError):
                    get_entry(self.cwd, blocked, ref)
            with self.assertRaises(ValueError):
                self.save(store=MemoryStore(blocked, self.cwd))
        for action in (backup, restore):
            with self.assertRaises(ValueError):
                action(self.store, "hidden.json")
        self.assertFalse(self.backups.exists())

    def test_facts_outlive_window_and_unverified_sources_are_rejected(self):
        class Past(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return super().now(tz) - datetime.timedelta(days=70)

        with patch.object(datetime, "datetime", Past):
            original = self.save("old fact")
        preference = remember(self.store, "s", "request:2", 4, "preference", "Use Chinese", "request:2")
        self.assertEqual([e["ref"] for e in iter_entries(self.cwd, self.config)], [preference])
        self.assertEqual([e["ref"] for e in get_facts(self.cwd, self.config)], [preference, original])
        for kind, text, source in (("fact", "a", "request:1"), ("summary", "{}", "request:2"),
                                   ("summary", "free text", "request:2"), ("fact", "API_KEY=private", "request:2"),
                                   ("fact", "a" * 501, "request:2"), ("fact", "a", "another file")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                remember(self.store, "s", "request:2", 4, kind, text, source)

    def test_backup_preserves_revisions_without_exporting_other_workspace_or_global_file(self):
        other = MemoryStore(self.config, self.target)
        foreign_ref = self.save("unrelated workspace", other)
        ref = self.save("original")
        review = self.store.update("s", ref, Review().revision, "correct", "replacement")
        changed = review.active_ref(ref)
        self.store.update("s", ref, review.revision, "archive")
        (self.home / "memory" / "MEMORY.md").write_bytes(b"unrelated global")
        project = self.cwd / ".thinkflow" / "memory" / "MEMORY.md"
        project.parent.mkdir(parents=True)
        project.write_bytes(b"project\r\n")
        self.config.facts = False
        result = backup(self.store, "本地-1.json")
        self.assertEqual(result, backup(self.store, "本地-1.json"))
        self.assertEqual(result["count"], 1)
        path = self.backups / result["file"]
        self.assertNotIn("unrelated", path.read_text(encoding="utf-8"))
        self.assertNotIn(foreign_ref, path.read_text(encoding="utf-8"))
        project.unlink()
        with patch.dict(os.environ, {"THINKFLOW_HOME": str(self.root / "recovery")}):
            self.assertEqual(restore(self.store, result["file"])["added"], 1)
            self.assertEqual(restore(self.store, result["file"])["added"], 0)
            self.assertEqual(project.read_bytes(), b"project\r\n")
            self.assertEqual(list(iter_archive(self.cwd, self.config)), [])
            self.config.facts = True
            self.assertEqual(get_entry(self.cwd, self.config, ref)["text"], "original")
            self.assertIn("replacement", self.store.recall(changed))
            self.assertEqual(next(r for r in self.store.catalog() if r["ref"] == ref)["status"], "archived")
            self.assertEqual(list(iter_archive(self.target, self.config)), [])

    def test_tamper_foreign_workspace_and_sparse_offsets_fail_before_restore(self):
        ref = self.save()
        backup(self.store, "base.json")
        original = (self.backups / "base.json").read_bytes()
        with patch.dict(os.environ, {"THINKFLOW_HOME": str(self.root / "recovery")}):
            for fault in ("hash", "workspace", "frame", "offset"):
                envelope = json.loads(original)
                payload = envelope["payload"]
                if fault == "workspace":
                    payload["workspace"] = workspace_id(self.target)
                if fault == "frame":
                    payload["records"][ref] = payload["records"][ref].replace("local note", "altered")
                if fault == "offset":
                    payload["records"][ref.replace(":0:", ":9999999999999999:")] = payload["records"].pop(ref)
                envelope["sha256"] = content_revision(_encode(payload)) if fault != "hash" else ""
                (self.backups / "bad.json").write_bytes(_encode(envelope))
                with self.subTest(fault=fault), self.assertRaises(ValueError):
                    restore(self.store, "bad.json")
                self.assertFalse((self.root / "recovery").exists())

    def test_backup_does_not_silently_omit_damaged_local_records(self):
        self.save("good record")
        self.save("bad record")
        log, = (self.home / "memory").glob("*.md")
        original = log.read_bytes()
        for damaged in (original.replace(b"bad record", b"changed"), original[:-1]):
            log.write_bytes(damaged)
            self.assertEqual(len(list(iter_archive(self.cwd, self.config))), 1)
            with self.assertRaisesRegex(ValueError, "校验"):
                backup(self.store, "incomplete.json")
            self.assertFalse((self.backups / "incomplete.json").exists())

    def test_conflicts_do_not_overwrite_later_revisions_or_existing_files(self):
        ref = self.save("original")
        backup(self.store, "base.json")
        self.store.update("s", ref, Review().revision, "correct", "local")
        self.save("second")
        backup(self.store, "new.json")
        with self.assertRaises(ValueError):
            backup(self.store, "base.json")
        with patch.dict(os.environ, {"THINKFLOW_HOME": str(self.root / "recovery")}):
            restore(self.store, "base.json")
            self.store.update("b", ref, Review().revision, "correct", "branch")
            with self.assertRaisesRegex(ValueError, "冲突"):
                restore(self.store, "new.json")
            only, = self.store.catalog()
            self.assertEqual(only["correction"], "branch")
            restore(self.store, "base.json")
            self.assertEqual(self.store.catalog()[0]["correction"], "branch")
        with patch.dict(os.environ, {"THINKFLOW_HOME": str(self.root / "other")}):
            existing = self.save("other")
            with self.assertRaisesRegex(ValueError, "冲突"):
                restore(self.store, "base.json")
            self.assertEqual(get_entry(self.cwd, self.config, existing)["text"], "other")

    def test_controlled_paths_and_sensitive_content(self):
        for name in ("../outside.json", "C:/x.json", "a/b.json", "a", "nul.json", "x" * 65 + ".json"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                backup(self.store, name)
        project = self.cwd / ".thinkflow" / "memory" / "MEMORY.md"
        project.parent.mkdir(parents=True)
        project.write_bytes(b"API_KEY=private-value")
        with self.assertRaisesRegex(ValueError, "敏感"):
            backup(self.store, "private.json")
        self.assertFalse(self.backups.exists())
        with patch("os.path.isjunction", side_effect=lambda p: Path(p) == self.backups):
            with self.assertRaises(PermissionError):
                restore(self.store, "private.json")

    def test_backup_checks_decoded_records_after_credentials_change(self):
        marker = 'rotated>"marker'
        self.save(marker)
        self.store.redact = lambda text: text.replace(marker, "[REDACTED]")
        with self.assertRaisesRegex(ValueError, "敏感"):
            backup(self.store, "escaped.json")
        self.assertFalse(self.backups.exists())

    def test_share_sends_only_selected_current_value_and_binds_to_target(self):
        ref = self.save("previous value")
        self.save("other value")
        corrected = self.store.update("source-person", ref, Review().revision, "correct", "intended value")
        preview = share_preview(self.store, ref, corrected.revision)
        self.assertEqual(preview, "intended value")
        for target in (self.cwd, "..", self.root / "missing"):
            with self.assertRaises(ValueError):
                share(self.store, "s", ref, target, corrected.revision)
        with self.assertRaises(ValueError):
            share(self.store, "s", ref, self.target, Review().revision)
        shared = share(self.store, "s", ref, str(self.target), corrected.revision)
        item = get_entry(self.target, MemoryConfig(), shared)
        self.assertEqual(item["text"], preview)
        self.assertEqual(item["source"], workspace_id(self.cwd) + "/" + corrected.active_ref(ref))
        for private in ("source-person", "editor", "previous value", "other value", str(self.cwd)):
            self.assertNotIn(private, str(item))
        with self.assertRaises(ValueError):
            get_entry(self.cwd, self.config, shared)
        archived = self.store.update("s", ref, corrected.revision, "archive")
        with self.assertRaises(ValueError):
            share_preview(self.store, ref, archived.revision)
        raw = append_record(self.cwd, self.config, "s", "request:1", 1, kind="dialogue", user="q", assistant="a")
        with self.assertRaisesRegex(ValueError, "原始对话"):
            share_preview(self.store, raw, Review().revision)
