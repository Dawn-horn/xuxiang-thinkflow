"""Offline integration of WorkBuddy-style injection, prompt reuse and source recall."""

import json
import os
import tempfile
import unittest
from collections import deque
from pathlib import Path
from unittest.mock import patch

import httpx

from src.cli import handle_slash_command
from src.context_budget import estimate_request_tokens
from src.desktop_service import DesktopService
from src.memory_history import related_work
from src.runtime import create_agent


class MemoryHistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = self.root / "project"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(self.home)}))
        self.global_file = self.home / "memory" / "MEMORY.md"
        self.global_file.parent.mkdir(parents=True)
        self.requests = []
        self.answers = deque()

    async def agent(self, workspace=None, **options):
        config = {"provider": "openai", "model": "fixture", "api_key": "test-key",
                  "enable_native_tools": False, "max_tokens": 1024, "max_retries": 0,
                  "base_url": "https://offline.invalid", **options}
        agent = create_agent(config, "stable-system", str(workspace or self.workspace), event_sink=lambda _: None)
        await agent.client.aclose()
        agent.client = httpx.AsyncClient(base_url=config["base_url"], transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(agent.close)
        return agent

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        frame = {"choices": [{"delta": {"content": self.answers.popleft()}, "finish_reason": "stop"}]}
        return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")

    async def test_unchanged_memory_preserves_earlier_wire_messages_in_both_formats(self):
        self.global_file.write_text("Keep the initial requirement.", encoding="utf-8")
        for protocol in ("openai", "anthropic"):
            agent = await self.agent(provider=protocol)
            agent.messages = [{"role": "user", "content": "start"}]
            first = agent.build_request_body("stable-system")
            agent.messages = agent._messages_with_current_runtime()
            agent.messages.extend([{"role": "assistant", "content": "done"}, {"role": "user", "content": "next"}])
            following = agent.build_request_body("stable-system")
            self.assertEqual(first["messages"], following["messages"][:len(first["messages"])])
            self.assertEqual(json.dumps(following).count("[CURRENT MEMORY"), 1)
            self.assertNotIn("[CURRENT MEMORY", json.dumps(agent.to_snapshot()))
            self.assertEqual(following, agent.build_request_body("stable-system"))
            self.assertEqual(following.get("system") or following["messages"][0]["content"], "stable-system")

    async def test_memory_only_on_wire_and_trace_survives_restore_and_rebuild(self):
        self.global_file.write_text("original-mark", encoding="utf-8")
        agent = await self.agent()
        (self.workspace / "sample").write_text("read me", encoding="utf-8")
        self.answers.extend(['<tf-read id="1" path="sample" />', "Read.", "Done."])
        await agent.run("First")
        self.assertEqual(len(self.requests), 2)
        old, = agent.message_stats()["memory_refs"]
        self.global_file.write_text("changed-mark", encoding="utf-8")
        agent.config.compaction.max_input_tokens = 100
        await agent.run("Next")
        new, = agent.message_stats()["memory_refs"]
        self.assertNotEqual(old, new)
        self.assertEqual(len(self.requests), 3)
        self.assertGreater(agent.compaction_count, 0)
        for n, request in enumerate(self.requests):
            wire = json.dumps(request)
            self.assertEqual(wire.count("[CURRENT MEMORY"), 1)
            self.assertEqual(wire.count("original-mark"), int(n < 2))
            self.assertEqual(wire.count("changed-mark"), int(n == 2))
        self.assertEqual(sum(agent.last_input_token_breakdown.values()), estimate_request_tokens(self.requests[-1]))
        snapshot = agent.to_snapshot()
        self.assertNotIn("changed-mark", json.dumps(snapshot))
        restored = await self.agent()
        restored.load_snapshot(snapshot)
        self.assertEqual([t.memory_refs for t in restored.usage.turns], [[old], [old], [new]])
        with self.assertRaisesRegex(ValueError, "changed"):
            await restored._recall_tool({"ref": old})
        self.assertIn("changed-mark", await restored._recall_tool({"ref": new}))

    async def test_only_project_evidence_recalled_and_original_is_reachable_over_text_protocol(self):
        first = await self.agent()
        plan = {"explanation": "", "steps": [{"id": "cache", "title": "修复鲸鱼缓存",
                "status": "completed", "acceptance": "private criteria", "evidence": ["1"]}],
                "context": {"decisions": ["鲸鱼缓存按目录隔离", "无关的日程约定"]}}
        self.answers.extend(['<tf-write id="1" path="cache_test.py">private content</tf-write>Done.',
                             f'<tf-update_plan id="2">{json.dumps(plan)}</tf-update_plan>Done.'])
        await first.run("private request")
        await first.run("save completed work")
        query = "鲸鱼缓存 cache_test.py"
        self.assertFalse(related_work(first.memory, first.session_id, query, []))
        second = await self.agent()
        self.answers.append("Okay.")
        await second.run(query)
        body = json.dumps(self.requests[-1], ensure_ascii=False)
        self.assertIn("鲸鱼缓存按目录隔离", body)
        for private in ("private content", "private criteria", "private request", "无关的日程约定"):
            self.assertNotIn(private, body)
        refs = second.message_stats()["memory_refs"]
        self.assertEqual(len(refs), 2)
        evidence = [await second._recall_tool({"ref": ref}) for ref in refs]
        step_ref, = [ref for ref, detail in zip(refs, evidence) if "鲸鱼缓存" in detail]
        self.assertIn(first.session_id, evidence[0])
        self.answers.extend([f'<tf-recall id="1" ref="{step_ref}" />', "Done."])
        await second.run("trace")
        self.assertIn('"evidence":["1"]', str(self.requests[-1]["messages"]))
        other = self.root / "unrelated"
        other.mkdir()
        foreign = await self.agent(other)
        self.assertFalse(related_work(foreign.memory, foreign.session_id, query, []))
        with self.assertRaises(ValueError):
            await foreign._recall_tool({"ref": step_ref})
        second.memory.config.enabled = False
        with self.assertRaises(ValueError):
            await second._recall_tool({"ref": step_ref})

    async def test_history_deduplicates_paths_omits_attachments_and_respects_budget(self):
        first = await self.agent()
        self.answers.append('<tf-write id="1" path="example.txt">start</tf-write>' +
                            "".join(f'<tf-append id="{i}" path="example.txt">!</tf-append>'
                                    for i in range(2, 12)) + "Done.")
        await first.run("create")
        second = await self.agent(memory={"recall_chars": 190})
        refs = []
        history = related_work(second.memory, second.session_id, "example.txt", refs)
        self.assertEqual(history.count("example.txt"), 1)
        self.assertLessEqual(len(history), 190)
        self.assertEqual(len(refs), 1)
        self.assertIn('"id":"11"', await second._recall_tool({"ref": refs[0]}))
        self.answers.append("Done.")
        await second.run("question\nexample.txt", user_request="question", attachment_paths=["frozen"])
        self.assertEqual(second.message_stats()["memory_refs"], [])
        for limit in (0, 80):
            second.memory.config.recall_chars = limit
            self.assertEqual(related_work(second.memory, second.session_id, "example.txt", []), "")

    async def test_desktop_branches_keep_their_own_source_identity(self):
        service = DesktopService()
        self.addAsyncCleanup(service.close)
        await service.dispatch("initialize", {"data_dir": str(self.root / "desktop"),
                               "config": {"base_url": "https://offline.invalid", "model": "fixture"}})
        await service.dispatch("open_workspace", {"cwd": str(self.workspace)})
        original = service.session_id
        self.assertEqual(service.agent.memory_session_id, original)
        await service.dispatch("fork_session")
        self.assertNotEqual(original, service.session_id)
        self.assertEqual(service.agent.memory_session_id, service.session_id)
        await service.dispatch("resume_session", {"session_id": original})
        self.assertEqual(service.agent.memory_session_id, original)

    async def test_exact_path_beats_more_recent_namesakes_and_suffix_is_not_a_term(self):
        agent = await self.agent()
        paths = ["app/index.ts", "ui/index.ts", "vendor/index.ts", "src/parser/index.ts",
                 "对局.json", "赛制.json", "卡牌.json"]
        entries = [{"receipts": [{"path": path}], "decisions": [], "steps": [], "ref": f"ref{i}",
                    "session_id": "other"} for i, path in enumerate(paths)]
        with patch("src.memory_history.iter_entries", return_value=entries):
            for query, index in [(r"打开 SRC\parser\index.ts", 3), ("请找卡牌.json", 6)]:
                refs = []
                excerpt = related_work(agent.memory, agent.session_id, query, refs)
                self.assertEqual(refs, [f"ref{index}"])
                self.assertIn(paths[index], excerpt)
            self.assertEqual(related_work(agent.memory, agent.session_id, "src/unknown.xml", []), "")

    async def test_once_per_user_search_and_local_trace_without_extra_requests(self):
        agent = await self.agent()
        self.global_file.write_text("global-marker", encoding="utf-8")
        (self.workspace / "toolfile").write_text("tool-only-result", encoding="utf-8")
        self.answers.extend(['<tf-read id="1" path="toolfile" />', "Answer.", "More."])
        with patch("src.memory_inject.related_work", wraps=related_work) as search:
            await agent.run("First question")
            self.assertEqual(search.call_count, 1)
            self.assertEqual(search.call_args.args[2], "First question")
            await agent.run("Second question")
            self.assertEqual(search.call_count, 2)
        self.assertEqual(len(self.requests), 3)
        ref, = agent.message_stats()["memory_refs"]
        with patch("src.cli.renderer.console.print") as display:
            handle_slash_command("/ctx " + ref, agent)
            self.assertIn("global-marker", display.call_args.args[0])
            self.assertFalse(display.call_args.kwargs["markup"])
        self.assertEqual(len(self.requests), 3)

    async def test_distinct_facts_keep_their_text_and_limits_are_independent(self):
        agent = await self.agent()
        text = "\n".join(f"- rule {i}: keep port {8100+i} unchanged." for i in range(80))
        self.global_file.write_text(text, encoding="utf-8")
        fixed = agent.memory.observation_block()
        self.assertIn(text, fixed)
        entry = {"ref": "memory:fixture", "session_id": "other", "steps": [], "receipts": [],
                 "decisions": ["缓存中禁止写入令牌", "缓存按会话失效", "缓存须记录来源"]}
        with patch("src.memory_history.iter_entries", return_value=[entry]):
            for limit in [0, 1, 90, 115, 800]:
                agent.memory.config.recall_chars = limit
                excerpt = related_work(agent.memory, agent.session_id, "缓存", [])
                self.assertLessEqual(len(excerpt), limit)
                self.assertEqual(fixed, agent.memory.observation_block())
                for fact in entry["decisions"]:
                    if fact[:4] in excerpt:
                        self.assertIn(fact, excerpt)
                    if limit == 800:
                        self.assertIn(fact, excerpt)
