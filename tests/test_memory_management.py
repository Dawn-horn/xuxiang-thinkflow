"""User actions, shared CLI/desktop sources and revision-aware retrieval, fully offline."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from src.cli import handle_slash_command
from src.desktop_service import DesktopService
from src.memory_inject import MemoryConfig, MemoryStore
from src.memory_history import related_work
from src.runtime import create_agent


class MemoryManagementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="tf-memory-")))
        self.cwd = self.root / "workspace"
        self.cwd.mkdir()
        self.home = self.root / "home"
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(self.home)}))
        self.requests = []
        self.config = dict(provider="openai", api_key="secret-fixture", base_url="https://offline.invalid",
                           model="fixture", max_retries=0, enable_native_tools=False)

    async def make(self, *answers):
        agent = create_agent(self.config, "system", str(self.cwd), event_sink=lambda _: None)
        self.addAsyncCleanup(agent.close)
        await agent.client.aclose()
        replies = iter(answers)

        def respond(request):
            self.requests.append(json.loads(request.content))
            frame = {"choices": [{"delta": {"content": next(replies)}, "finish_reason": "stop"}]}
            return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")

        agent.client = httpx.AsyncClient(base_url=self.config["base_url"], transport=httpx.MockTransport(respond))
        return agent

    async def seed(self):
        first = await self.make('<tf-write id="1" path="alpha.md">first</tf-write>Done.')
        await first.run("Private conversation")
        self.assertEqual(first.stopped_reason, "completed")
        item, = first.memory.catalog()
        self.assertEqual(item["session_id"], first.session_id)
        return item

    async def test_correction_archive_restore_revert_and_exact_revision_after_restart(self):
        item = await self.seed()
        ref = item["ref"]
        log, = (self.home / "memory").glob("*.md")
        original = log.read_bytes()
        agent = await self.make("OK.", "OK.", "OK.", "OK.")
        store = agent.memory
        await agent.run("alpha.md")
        self.assertIn(ref, agent.message_stats()["memory_refs"])
        changed = store.update(agent.session_id, ref, item["revision"], "correct", "改用 beta.md")
        changed_ref = changed.active_ref(ref)
        self.assertIn(changed_ref, store.recall("memory:search", query="alpha.md"))
        self.assertNotIn("alpha.md", store.recall("memory:search", query="alpha.md"))
        await agent.run("alpha.md")
        self.assertEqual(agent.message_stats()["memory_refs"], [changed_ref])
        self.assertIn("改用 beta.md", self.requests[-1]["messages"][-1]["content"])
        with self.assertRaisesRegex(ValueError, "已变化"):
            store.update(agent.session_id, ref, item["revision"], "archive")
        update2 = store.update(agent.session_id, ref, changed.revision, "correct", "改用 gamma.md")
        self.assertIn("beta.md", store.recall(changed_ref))
        self.assertNotIn("beta.md", store.recall(update2.active_ref(ref)))
        archived = store.update(agent.session_id, ref, update2.revision, "archive")
        await agent.run("alpha.md")
        self.assertEqual(agent.message_stats()["memory_refs"], [])
        self.assertNotIn(ref, store.recall("memory:search", query="alpha.md"))
        self.assertEqual(store.catalog()[0]["status"], "archived")
        restored = store.update(agent.session_id, ref, archived.revision, "restore")
        await agent.run("alpha.md")
        self.assertIn("gamma.md", self.requests[-1]["messages"][-1]["content"])
        fresh = MemoryStore(MemoryConfig(), self.cwd)
        self.assertIn("beta.md", fresh.recall(changed_ref))
        self.assertIn("gamma.md", fresh.catalog()[0]["title"])
        fresh.update(agent.session_id, ref, restored.revision, "revert")
        self.assertEqual(fresh.catalog()[0]["title"], "alpha.md")
        detail = fresh.inspect(ref)["text"]
        for value in ("beta.md", "gamma.md", item["session_id"], agent.session_id, item["request"], "alpha.md"):
            self.assertIn(value, detail)
        self.assertEqual(original, log.read_bytes())
        self.assertEqual(len(self.requests), 5)

    async def test_pin_outside_automatic_window_and_workspace_isolation(self):
        item = await self.seed()
        agent = await self.make()
        foreign = MemoryStore(MemoryConfig(), self.root / "elsewhere")
        with patch("src.memory_history.iter_entries", return_value=[]):
            self.assertFalse(related_work(agent.memory, agent.session_id, "alpha.md", []))
            pinned = agent.memory.update(agent.session_id, item["ref"], item["revision"], "pin")
            self.assertIn("alpha.md", related_work(agent.memory, agent.session_id, "alpha.md", []))
            self.assertFalse(related_work(agent.memory, agent.session_id, "unrelated", []))
            self.assertEqual(foreign.catalog(), [])
            with self.assertRaises(ValueError):
                foreign.update(agent.session_id, item["ref"], item["revision"], "pin")
            with self.assertRaises(ValueError):
                foreign.inspect(item["ref"])
            agent.memory.update(agent.session_id, item["ref"], pinned.revision, "unpin")
            self.assertFalse(related_work(agent.memory, agent.session_id, "alpha.md", []))

    async def test_cli_and_desktop_use_one_review_with_guarded_mutations(self):
        item = await self.seed()
        cli = await self.make()
        ref = item["ref"]
        with patch("src.cli.renderer.console.print") as output:
            handle_slash_command(f"/memory correct {ref}@{item['revision']} 改用 desktop.md", cli)
            handle_slash_command("/memory show " + ref, cli)
            self.assertIn("desktop.md", output.call_args.args[0])
        service = DesktopService()
        self.addAsyncCleanup(service.close)
        await service.dispatch("initialize", {"data_dir": str(self.root / "app"), "config": self.config})
        await service.dispatch("open_workspace", {"cwd": str(self.cwd)})
        sid = service.session_id
        result = await service.dispatch("memory_list", dict(session_id=sid, query="desktop.md"))
        self.assertEqual(result["refs"], [])
        row, = result["items"]
        self.assertEqual(row["correction"], "改用 desktop.md")
        info = await service.dispatch("memory_read", dict(session_id=sid, ref=row["active_ref"], offset=0))
        self.assertIn("desktop.md", info["text"])
        self.assertIsNone(info["next_offset"])
        args = dict(session_id=sid, ref=ref, revision=row["revision"], action="archive")
        service.task = asyncio.create_task(asyncio.sleep(0))
        with self.assertRaises(ValueError):
            await service.dispatch("memory_update", args)
        await service.task
        self.assertTrue((await service.dispatch("memory_update", args))["ok"])
        self.assertEqual(cli.memory.catalog()[0]["status"], "archived")
        await service.dispatch("new_session")
        for method in ("memory_list", "memory_read", "memory_update"):
            with self.assertRaises(ValueError):
                await service.dispatch(method, args)
        self.assertEqual(len(self.requests), 1)

    async def test_file_paging_sensitive_text_read_only_source_and_disabled_memory(self):
        item = await self.seed()
        agent = await self.make()
        memory = agent.memory
        file = self.home / "memory" / "MEMORY.md"
        file.write_text("secret-fixture " + "常" * 8200, encoding="utf-8")
        row = memory.catalog()[0]
        page = memory.inspect(row["ref"])
        self.assertEqual(page["next_offset"], 8000)
        self.assertNotIn("secret-fixture", str([row, page, memory.observation_block()]))
        self.assertIsNone(memory.inspect(row["ref"], 8000)["next_offset"])
        with self.assertRaises(ValueError):
            memory.update(agent.session_id, row["ref"], row["revision"], "pin")
        for text in (self.config["api_key"], "API_KEY=dummy", "", "a" * 501):
            with self.assertRaises(ValueError):
                memory.update(agent.session_id, item["ref"], item["revision"], "correct", text)
        memory.config.enabled = False
        for action in (memory.catalog, lambda: memory.inspect(row["ref"]),
                       lambda: memory.recall("memory:search", query="alpha"),
                       lambda: memory.update(agent.session_id, item["ref"], item["revision"], "pin")):
            with self.assertRaises(ValueError):
                action()

    async def test_corrupt_state_cannot_silently_unarchive_a_memory(self):
        item = await self.seed()
        agent = await self.make("OK.")
        agent.memory.update(agent.session_id, item["ref"], item["revision"], "archive")
        review, = (self.home / "memory" / "reviews").glob("*.json")
        review.write_bytes(review.read_bytes().replace(b"archive", b"pin"))
        with self.assertRaisesRegex(ValueError, "损坏"):
            agent.memory.catalog()
        with self.assertLogs("src.memory_inject", level="WARNING"):
            await agent.run("alpha.md")
        self.assertNotIn(item["ref"], str(self.requests[-1]))
        self.assertEqual(agent.stopped_reason, "completed")

    async def test_other_client_can_invalidate_same_user_request_between_tool_rounds(self):
        item = await self.seed()
        a, b = await self.make(), await self.make()
        a.conversation.record_request(0, "alpha.md", "alpha.md")
        a.messages = [{"role": "user", "content": "alpha.md"}]
        def wire():
            refs = []
            body = a.build_request_body("system", memory_refs=refs)
            return refs, json.dumps(body["messages"])
        self.assertEqual(wire()[0], [item["ref"]])
        update = b.memory.update(b.session_id, item["ref"], item["revision"], "correct", "use v2")
        self.assertIn("use v2", wire()[1])
        b.memory.update(b.session_id, item["ref"], update.revision, "archive")
        self.assertEqual(wire()[0], [])
        self.assertNotIn("use v2", wire()[1])

    async def test_same_correction_different_original_paths_use_matching_evidence(self):
        item = await self.seed()
        second = await self.make('<tf-write id="1" path="other.md">other</tf-write>Done.')
        await second.run("Second")
        for row in second.memory.catalog():
            second.memory.update(second.session_id, row["ref"], row["revision"], "correct", "common decision")
        refs = []
        history = related_work(second.memory, second.session_id, "alpha.md", refs)
        self.assertIn("common decision", history)
        self.assertEqual(len(refs), 1)
        self.assertTrue(refs[0].startswith(item["ref"] + ":v"))

    async def test_new_credentials_redacted_from_preexisting_evidence(self):
        item = await self.seed()
        agent = await self.make()
        marker = "old-text-later-used-as-key"
        review = agent.memory.update(agent.session_id, item["ref"], item["revision"], "correct",
                                     "alpha migration " + marker)
        reader = await self.make()
        reader.set_output_secrets([marker])
        memory = reader.memory
        for text in (str(memory.catalog()), memory.inspect(item["ref"])["text"],
                     memory.recall(review.active_ref(item["ref"])),
                     memory.recall("memory:search", query="alpha"),
                     related_work(memory, reader.session_id, "alpha", [])):
            self.assertIn("[REDACTED]", text)
            self.assertNotIn(marker, text)
