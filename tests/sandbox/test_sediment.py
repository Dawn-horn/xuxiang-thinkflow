"""Exercise automatic sediment through the normal agent and a local transport."""

import asyncio
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from src.memory.sediment import SedimentObserver, get_entry, iter_archive, iter_entries, memory_directory, workspace_id
from src.runtime import create_agent
from src.session import SessionStore


class SedimentAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thinkflow-sediment-")))
        self.home_dir = root / "home"
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(self.home_dir),
                                                  "THINKFLOW_PORTABLE_ROOT": ""}))
        self.workspace = root / "work"
        self.workspace.mkdir()
        self.log_dir = self.home_dir / "memory"
        self.responses = deque()
        self.events = []

    async def make_agent(self, memory=None):
        agent = create_agent(
            {"provider": "openai", "base_url": "http://127.0.0.1:1", "model": "fixture",
             "api_key": "fixture-key", "enable_native_tools": False, "memory": memory or {}},
            system_prompt="test", cwd=str(self.workspace), event_sink=self.events.append,
        )
        await agent.client.aclose()
        agent.client = httpx.AsyncClient(
            base_url="http://127.0.0.1:1", transport=httpx.MockTransport(self.response),
        )
        self.addAsyncCleanup(agent.close)
        return agent

    def response(self, _request):
        frame = {"choices": [{"delta": {"content": self.responses.popleft()}, "finish_reason": "stop"}]}
        return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")

    def read_log(self, directory=None):
        return "".join(path.read_text(encoding="utf-8") for path in (directory or self.log_dir).glob("*.md"))

    async def test_only_successful_non_replayed_writes_are_logged(self):
        agent = await self.make_agent()
        target = self.workspace / "created.txt"
        write = f'<tf-write id="1" path="{target.as_posix()}">saved</tf-write>Done.'
        self.responses.extend([
            "Hello.", write, write,
            '<tf-write id="2" path="failed-turn.txt">saved</tf-write>'
            '<tf-write id="3" path="unfinished.txt">incomplete',
            '<tf-read id="4" path="created.txt" />',
            "Read complete.",
        ])
        await agent.run("Idle chat")
        self.assertEqual(self.read_log(), "")

        await agent.run("Write a file")
        self.assertEqual(target.read_text(encoding="utf-8"), "saved")
        log = self.read_log()
        self.assertIn("`write` created.txt (id=1)", log)
        self.assertFalse((self.workspace / ".thinkflow").exists())

        await agent.run("Repeat the completed write")
        self.assertEqual(self.read_log(), log)

        await agent.run("Produce a failed turn followed by read-only recovery")
        self.assertTrue((self.workspace / "failed-turn.txt").is_file())
        self.assertFalse((self.workspace / "unfinished.txt").exists())
        self.assertTrue(any(event.get("failed") for event in self.events if event["type"] == "turn_finished"))
        self.assertTrue(any(event["type"] == "tool_completed" and event["tool"] == "read"
                            and event["status"] == "success" for event in self.events))
        self.assertEqual(self.read_log(), log)
        self.assertFalse(self.responses)

    async def test_memory_and_sediment_can_be_disabled_independently(self):
        for options in ({"enabled": False}, {"auto_sediment": False}):
            with self.subTest(options=options):
                agent = await self.make_agent(options)
                self.responses.append('<tf-write id="1" path="disabled.txt">saved</tf-write>Done.')
                await agent.run("Write without sediment")
                self.assertTrue((self.workspace / "disabled.txt").is_file())
                self.assertEqual(self.read_log(), "")

    async def test_custom_directory_resolves_relative_to_workspace(self):
        agent = await self.make_agent({"sediment_dir": "daily"})
        self.responses.append('<tf-write id="1" path="custom.txt">saved</tf-write>Done.')
        await agent.run("Write with a custom sediment directory")
        self.assertIn("`write` custom.txt (id=1)", self.read_log(self.workspace / "daily"))
        self.assertEqual(self.read_log(), "")

    async def test_default_without_explicit_home_uses_workspace(self):
        with patch.dict(os.environ), patch.object(Path, "home", return_value=self.home_dir):
            del os.environ["THINKFLOW_HOME"]
            agent = await self.make_agent()
            self.responses.append('<tf-write id="1" path="local.txt">saved</tf-write>Done.')
            await agent.run("Write with the regular launcher")
            self.assertIn("`write` local.txt (id=1)", self.read_log(self.workspace / ".thinkflow" / "memory"))
            self.assertEqual(self.read_log(), "")

    async def test_workspace_bound_refs_and_dynamic_session(self):
        agent = await self.make_agent()
        config = agent.config.memory
        other = self.workspace.parent / "other"
        other.mkdir()
        self.responses.extend([
            '<tf-write id="1" path="fixture-key.txt">private content</tf-write>Private answer.',
            '<tf-touch id="2" path="中文.txt" />Done.',
        ])
        await agent.run("Private request")
        first = next(iter_entries(self.workspace, config))
        self.assertEqual(first["session_id"], agent.session_id)
        self.assertEqual(first["receipts"], [{"id": "1", "tool": "write", "path": "[REDACTED].txt"}])
        agent.load_snapshot({**agent.to_snapshot(), "session_id": "restored"})
        await agent.run("Another request")
        last, previous = iter_entries(self.workspace, config)
        self.assertEqual((last["turn"], last["request"], last["session_id"]), (2, "request:2", "restored"))
        self.assertEqual([last], list(iter_entries(self.workspace, config, limit=1)))
        self.assertEqual(first, previous)
        self.assertEqual(first, get_entry(self.workspace, config, first["ref"]))
        self.assertEqual(list(iter_entries(other, config)), [])
        with self.assertRaises(ValueError):
            get_entry(other, config, first["ref"])
        with self.assertRaises(ValueError):
            get_entry(self.workspace, config, "memory:../MEMORY.md:0:abc")
        for text in ("fixture-key", "private content", "Private request", "Private answer", str(self.workspace)):
            self.assertNotIn(text, self.read_log())
        config.enabled = False
        self.assertEqual(list(iter_entries(self.workspace, config)), [])
        with self.assertRaises(ValueError):
            get_entry(self.workspace, config, last["ref"])

    async def test_log_integrity_and_bounded_scans(self):
        agent = await self.make_agent()
        config = agent.config.memory
        self.log_dir.mkdir(parents=True)
        path = self.log_dir / f"{datetime.date.today()}.md"
        old_log = "\n## 01:02 自动沉淀\n\n- `write` legacy.txt (id=0)\n".encode()
        path.write_bytes(old_log)
        self.responses.append('<tf-touch id="1" path="saved.txt" />Done.')
        await agent.run("Make a file")
        original = path.read_bytes()
        self.assertTrue(original.startswith(old_log))
        entry, = iter_entries(self.workspace, config)
        path.write_bytes(original + b"x" * (512 * 1024))
        self.assertEqual(list(iter_entries(self.workspace, config)), [])
        self.assertEqual(get_entry(self.workspace, config, entry["ref"]), entry)
        for changed in (original.replace(b"saved.txt", b"other.txt"), original[:-1]):
            path.write_bytes(changed)
            self.assertEqual(list(iter_entries(self.workspace, config)), [])
            with self.assertRaises(ValueError):
                get_entry(self.workspace, config, entry["ref"])
            self.assertEqual(changed, path.read_bytes())

    async def test_archive_reads_old_and_split_records_once(self):
        agent = await self.make_agent()
        config = agent.config.memory
        self.assertEqual(memory_directory(self.workspace, config), self.log_dir.resolve())
        self.responses.extend(['<tf-touch id="1" path="older.txt" />Done.',
                               '<tf-touch id="2" path="recent.txt" />Done.'])

        class Past(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return super().now(tz) - datetime.timedelta(days=70)

        with patch.object(datetime, "datetime", Past):
            await agent.run("Earlier work")
        old, = iter_archive(self.workspace, config)
        self.assertEqual(old["workspace"], workspace_id(self.workspace))
        path, = self.log_dir.glob("*.md")
        # Exclude the original entry from the daily tail as well as the date window.
        with path.open("ab") as f:
            f.write(b"x" * (2 * 512 * 1024 - 32))
        await agent.run("Current work")
        recent, = iter_entries(self.workspace, config)
        self.assertEqual(list(iter_archive(self.workspace, config)), [recent, old])
        self.assertEqual(get_entry(self.workspace, config, old["ref"]), old)
        self.assertEqual(list(iter_archive(self.workspace.parent / "other", config)), [])
        config.enabled = False
        self.assertEqual(list(iter_archive(self.workspace, config)), [])

    async def test_manual_archive_and_direct_lookup_allow_large_turns(self):
        agent = await self.make_agent()
        config = agent.config.memory
        rows = "".join(f"- `touch` {'x' * 120}/{i}.txt (id={i})\n" for i in range(4096))
        self.assertGreater(len(rows), 512 * 1024)
        self.responses.append('<tf-touch id="1" path="example.txt" />Done.')
        with patch.object(SedimentObserver, "_receipt_line", return_value=rows):
            await agent.run("Produce a large batch")
        self.assertEqual(list(iter_entries(self.workspace, config)), [])
        entry, = iter_archive(self.workspace, config)
        self.assertEqual(len(entry["receipts"]), 4096)
        self.assertEqual(get_entry(self.workspace, config, entry["ref"]), entry)

    async def test_unicode_and_unusable_paths_do_not_lose_neighbouring_receipts(self):
        agent = await self.make_agent()
        config = agent.config.memory
        special = "测试\u2028👩\u200d💻 (id=42).txt"
        self.responses.append(f'<tf-touch id="1" path="{special}" /><tf-touch id="2" path="normal" />Done.')
        await agent.run("Write files")
        first, = iter_entries(self.workspace, config)
        self.assertEqual([r["path"] for r in first["receipts"]], [special, "normal"])
        self.assertEqual(get_entry(self.workspace, config, first["ref"]), first)
        agent.events.turn += 1
        agent.events.emit("turn_started")
        for name, path in (("broken", "bad\x00path"), ("outside", "../other"), ("id (3)", "valid.txt")):
            agent.events.emit("tool_completed", tool="write", status="success", path=path, dest="", id=name)
        agent.events.emit("turn_finished", error="", failed=False)
        last, previous = iter_archive(self.workspace, config)
        self.assertEqual(previous, first)
        self.assertEqual(last["receipts"], [{"tool": "write", "path": "valid.txt", "id": "id (3)"}])

    async def test_portable_identity_survives_relocation(self):
        with patch.dict(os.environ, {"THINKFLOW_PORTABLE_ROOT": str(self.workspace.parent)}):
            agent = await self.make_agent()
            self.responses.append('<tf-touch id="1" path="portable.txt" />Done.')
            await agent.run("Make a portable file")
            entry = next(iter_entries(self.workspace, agent.config.memory))
            new_root = self.workspace.parent / "moved"
            new_home = new_root / "home"
            (new_home / "memory").mkdir(parents=True)
            for log in self.log_dir.glob("*.md"):
                (new_home / "memory" / log.name).write_bytes(log.read_bytes())
            with patch.dict(os.environ, {"THINKFLOW_PORTABLE_ROOT": str(new_root),
                                         "THINKFLOW_HOME": str(new_home)}):
                self.assertEqual(get_entry(new_root / "work", agent.config.memory, entry["ref"]), entry)

    async def test_only_new_evidenced_plan_completions_are_logged(self):
        agent = await self.make_agent()
        config = agent.config.memory
        (self.workspace / "input.txt").write_text("secret contents", encoding="utf-8")
        self.responses.extend(['<tf-read id="1" path="input.txt" />', "Read."])
        await agent.run("Inspect")
        plan = {"explanation": "private explanation", "steps": [{
            "id": "inspect", "title": "Check fixture-key", "acceptance": "private criteria",
            "status": "completed", "evidence": ["1"],
        }], "context": {"decisions": ["Use API_KEY=hidden"]}}

        def update(number):
            return f'<tf-update_plan id="{number}">{json.dumps(plan)}</tf-update_plan>Done.'

        self.responses.append(update(2))
        await agent.run("Reflect")
        entry, = iter_entries(self.workspace, config)
        self.assertEqual(entry["receipts"], [])
        self.assertEqual(entry["plan_id"], "2")
        self.assertEqual(entry["steps"], [{"id": "inspect", "title": "Check [REDACTED]", "evidence": ["1"]}])
        self.assertEqual(entry["decisions"], ["Use API_KEY=[REDACTED]"])
        for text in ("fixture-key", "hidden", "secret contents", "private explanation", "private criteria"):
            self.assertNotIn(text, self.read_log())
        self.responses.append(update(3))
        await agent.run("Repeat")
        self.assertEqual(list(iter_entries(self.workspace, config)), [entry])
        plan["context"]["decisions"].append("Keep local")
        plan["steps"].append({**plan["steps"][0], "id": "inspect-again"})
        self.responses.append(update(4))
        await agent.run("Second completion")
        latest, previous = iter_entries(self.workspace, config)
        self.assertEqual(previous, entry)
        self.assertEqual([s["id"] for s in latest["steps"]], ["inspect-again"])
        self.assertEqual(latest["decisions"], ["Keep local"])
        plan["steps"][1]["evidence"] = ["missing"]
        plan["context"]["decisions"].append("Not validated")
        self.responses.extend([update(5), "Stopped."])
        await agent.run("Try invalid evidence")
        self.assertTrue(any(event["type"] == "tool_completed" and event["id"] == "5"
                            and event["status"] != "success" for event in self.events))
        self.assertEqual(list(iter_entries(self.workspace, config)), [latest, entry])

    async def test_decision_waits_for_later_evidence_and_is_saved_once(self):
        agent = await self.make_agent()
        config = agent.config.memory
        (self.workspace / "inputs.txt").write_text("secret contents", encoding="utf-8")
        step = {"id": "first", "title": "接口👩\u200d💻", "acceptance": "checked", "status": "in_progress",
                "evidence": []}
        plan = {"explanation": "inspect", "steps": [step],
                "context": {"decisions": ["保留👩\u200d💻 fixture-key", "obsolete"]}}
        self.responses.append(f'<tf-update_plan id="1">{json.dumps(plan)}</tf-update_plan>Working.')
        self.responses.append('<tf-read id="2" path="inputs.txt" />')
        step.update(status="completed", evidence=["receipt:2"])
        plan["context"]["decisions"].pop()
        self.responses.append(f'<tf-update_plan id="3">{json.dumps(plan)}</tf-update_plan>Done.')
        await agent.run("Inspect inputs")
        first, = iter_entries(self.workspace, config)
        self.assertEqual(first["turn"], 3)
        self.assertEqual(first["steps"], [{"id": "first", "title": step["title"], "evidence": ["2"]}])
        self.assertEqual(first["decisions"], ["保留👩\u200d💻 [REDACTED]"])
        self.assertEqual(first["plan_id"], "3")
        self.assertNotIn("fixture-key", self.read_log())
        plan["steps"].append({**step, "id": "next"})
        plan.pop("context")
        self.responses.append(f'<tf-update_plan id="4">{json.dumps(plan)}</tf-update_plan>Done.')
        await agent.run("Review")
        latest, prior = iter_archive(self.workspace, config)
        self.assertEqual(prior, first)
        self.assertEqual(latest["decisions"], [])

    async def test_pending_decision_resumes_in_a_fresh_process(self):
        agent = await self.make_agent()
        store = SessionStore(str(self.workspace.parent / "session.json"), cwd=str(self.workspace))
        store.bind(agent)
        (self.workspace / "data.txt").write_text("input", encoding="utf-8")
        plan = {"explanation": "inspect", "steps": [{
            "id": "paused", "title": "Review data", "acceptance": "checked", "status": "blocked", "evidence": [],
        }], "context": {"decisions": ["Keep the local index"]}}
        self.responses.extend(['<tf-read id="1" path="data.txt" />',
                               f'<tf-update_plan id="2">{json.dumps(plan)}</tf-update_plan>Paused.'])
        await agent.run("Review when ready")
        store.unbind()
        snapshot = store.load()
        marker, = snapshot["pending_memory_decisions"]
        self.assertRegex(marker, r"^[a-f0-9]{32}$")
        self.assertEqual(self.read_log(), "")
        agent.load_snapshot({**snapshot, "session_id": "branch"})
        self.assertNotIn("pending_memory_decisions", agent.to_snapshot())
        agent.load_snapshot(snapshot)
        self.assertEqual(agent.to_snapshot()["pending_memory_decisions"], [marker])
        agent.reset_session()
        self.assertNotIn("pending_memory_decisions", agent.to_snapshot())

        resume = r'''
import asyncio, json, sys
import httpx
from src.runtime import create_agent
from src.session import SessionStore

async def complete():
    store = SessionStore(sys.argv[1], cwd=sys.argv[2])
    url = "http://127.0.0.1:1"
    agent = create_agent({"base_url": url, "model": "fixture", "api_key": "fixture-key"},
                         system_prompt="test", cwd=sys.argv[2], event_sink=lambda _: None, session_store=store)
    agent.load_snapshot(store.load())
    await agent.client.aclose()
    step = {**agent.task_plan["steps"][0], "status": "completed", "evidence": ["receipt:1"]}
    plan = json.dumps({"steps": [step], "explanation": "checked"})
    reply = f'<tf-update_plan id="3">{plan}</tf-update_plan>Complete.'
    frame = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}]}
    def response(_):
        return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")
    agent.client = httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(response))
    await agent.run("Continue")
    await agent.close()

asyncio.run(complete())
'''
        result = await asyncio.to_thread(
            subprocess.run, [sys.executable, "-B", "-c", resume, str(store.path), str(self.workspace)],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        entry, = iter_archive(self.workspace, agent.config.memory)
        self.assertEqual(entry["session_id"], snapshot["session_id"])
        self.assertEqual(entry["decisions"], ["Keep the local index"])
        self.assertEqual(entry["steps"][0]["evidence"], ["1"])
        self.assertNotIn("pending_memory_decisions", store.load())

    async def test_cancelled_turn_discards_its_successful_receipts(self):
        agent = await self.make_agent()
        written = asyncio.Event()

        def record_event(event):
            self.events.append(event)
            if event["type"] == "tool_completed" and event["status"] == "success":
                written.set()

        class IncompleteStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                frame = {"choices": [{"delta": {
                    "content": '<tf-write id="1" path="cancelled.txt">saved</tf-write>',
                }}]}
                yield f"data: {json.dumps(frame)}\n\n".encode()
                await asyncio.Future()

        agent.events.sink = record_event
        await agent.client.aclose()
        agent.client = httpx.AsyncClient(base_url="http://127.0.0.1:1", transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=IncompleteStream()),
        ))
        run = asyncio.create_task(agent.run("Write then leave stream open"))
        try:
            await asyncio.wait_for(written.wait(), timeout=5)
        finally:
            run.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await run
        self.assertTrue((self.workspace / "cancelled.txt").is_file())
        self.assertEqual(self.read_log(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
