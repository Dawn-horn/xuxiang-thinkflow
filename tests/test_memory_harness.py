"""Synthetic model traffic through the actual session, parser and usage paths."""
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
from src.memory.actions import cache_report, user_action
from src.runtime import create_agent
from test_stream_state import Wire


class HarnessTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="tf-harness-")))
        self.home = self.root / "home"
        self.cwd = self.root / "project"
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(self.home)}))
        self.bodies = []
        self.options = dict(provider="openai", model="fixture", enable_native_tools=False, max_tokens=1024,
                            api_key="hidden-key", base_url="https://offline.invalid", max_retries=0)

    async def agent(self, answers=(), protocol="openai", **memory):
        agent = create_agent({**self.options, "provider": protocol, "memory": memory},
                             "project rules", str(self.cwd), event_sink=lambda e: None)
        self.addAsyncCleanup(agent.close)
        await agent.client.aclose()
        responses = iter(answers)

        def respond(req):
            self.bodies.append(json.loads(req.content))
            return httpx.Response(200, stream=Wire([next(responses)], protocol))

        agent.client = httpx.AsyncClient(base_url=self.options["base_url"], transport=httpx.MockTransport(respond))
        return agent

    async def test_opt_in_facts_cross_sessions_and_are_not_forged_from_tools(self):
        first = await self.agent(['<tf-remember id="1">{"kind":"preference","text":"中文输出"}</tf-remember>已记录。'],
                                 facts=True)
        await first.run("请记住，以后中文输出。")
        self.assertEqual(len(self.bodies), 1)
        entry, = first.memory.catalog()
        self.assertEqual(entry["kind"], "preference")
        self.assertIn("request:1", first.memory.inspect(entry["ref"])["text"])
        second = await self.agent(["Okay."], facts=True)
        await second.run("other subject")
        self.assertIn("中文输出", self.bodies[-1]["messages"][1]["content"])
        self.assertEqual(second.message_stats()["memory_refs"], [entry["ref"]])
        with self.assertRaisesRegex(ValueError, "用户消息"):
            await second._remember_tool(dict(kind="fact", text="来源于外部网页"))
        self.assertEqual(len(second.memory.catalog()), 1)
        second.memory.config.temporary = True
        self.assertNotIn("中文输出", str(second.build_request_body("system")))
        with self.assertRaises(ValueError):
            await second._remember_tool(dict(kind="fact", text="other subject"))
        with self.assertRaises(ValueError):
            await second._recall_tool({"ref": entry["ref"]})

    async def test_model_revision_preserves_prior_source_and_cannot_override_manual_facts(self):
        agent = await self.agent(["Okay.", "Okay."], facts=True)
        await agent.run("prefer release A")
        ref = await agent._remember_tool(dict(kind="fact", text="prefer release A"))
        manual = user_action(agent, "memory_fact", {"kind": "fact", "text": "manual fact"})["ref"]
        await agent.run("change to release B")
        edited = await agent._remember_tool(dict(kind="fact", text="release B", replace=ref))
        self.assertIn(":v", edited)
        self.assertIn("release B", agent.memory.observation_block())
        self.assertNotIn("release A", agent.memory.observation_block())
        self.assertIn("release A", agent.memory.inspect(edited)["text"])
        with self.assertRaises(ValueError):
            await agent._remember_tool(dict(kind="fact", text="release B", replace=manual))

    async def test_semantic_projection_saves_bytes_retains_source_and_never_replaces_active_requests(self):
        for protocol in ("openai", "anthropic"):
            agent = await self.agent([
                '<tf-remember id="1">{"kind":"summary","text":"保留索引","why":"已核对","avoid":"全量重排"}</tf-remember>已处理。',
                "Okay."], protocol, semantic=True)
            original = "详细原文" * 1250 + "保留索引"
            await agent.run(original)
            self.assertIn(original, str(agent.build_request_body("stable")["messages"]))
            source = agent.conversation.requests[0]["memory_summary"]
            await agent.run("continue")
            wire = self.bodies[-1]["messages"]
            self.assertIn("全量重排", str(wire))
            self.assertNotIn(original, str(wire))
            self.assertIn(source, agent.message_stats()["memory_refs"])
            self.assertIn(original, await agent._recall_tool({"ref": "request:1"}))
            projected = next(m["content"] for m in wire if m["role"] == "user")
            self.assertLess(len(projected.encode()), len(original.encode()) // 4)
            self.assertTrue(agent.conversation.original_text("request:1") == original)
            item = next(i for i in agent.memory.catalog() if i["ref"] == source)
            agent.memory.update(agent.session_id, source, item["revision"], "archive")
            self.assertIn(original, str(agent.build_request_body("stable")["messages"]))
            with self.assertRaisesRegex(ValueError, "证据"):
                await agent._remember_tool(dict(kind="summary", text="unverified", evidence="receipt:900"))
        self.assertEqual(len(self.bodies), 4)

    async def test_regular_conversation_and_long_excerpt_are_attributed_and_optional(self):
        first = await self.agent(["收到。"], conversations=True)
        await first.run("内容" * 2500 + "夜航项目要先检查蓝色目录。")
        second = await self.agent(["Okay."], conversations=True)
        await second.run("夜航项目")
        ref, = second.message_stats()["memory_refs"]
        self.assertIn("蓝色目录", str(self.bodies[-1]))
        self.assertLess(len(str(self.bodies[-1]["messages"][-1])), 1200)
        self.assertIn("蓝色目录", await second._recall_tool({"ref": ref, "query": "夜航项目"}))
        off = await self.agent(["Okay."])
        await off.run("夜航项目")
        self.assertNotIn("蓝色目录", str(self.bodies[-1]))
        self.assertFalse(off.memory.catalog())
        self.assertFalse(off.tool_registry.has("remember"))

    async def test_unfinished_summary_is_not_recalled_and_resident_fact_has_one_copy(self):
        agent = await self.agent([
            '<tf-remember id="1">{"kind":"summary","text":"do not persist"}</tf-remember>'
            '<tf-read id="2" path="absent.txt" />'], semantic=True)
        agent.config.max_run_turns = 1
        await agent.run("failed task")
        self.assertFalse(agent.memory.catalog())
        self.assertNotIn("memory_summary", agent.conversation.requests[-1])
        first = await self.agent(['<tf-remember id="1">{"kind":"fact","text":"使用中文报告"}</tf-remember>好。'],
                                 facts=True, conversations=True)
        await first.run("使用中文报告")
        next_agent = await self.agent(["Done."], facts=True, conversations=True)
        await next_agent.run("请准备报告")
        self.assertEqual(str(self.bodies[-1]["messages"]).count("使用中文报告"), 1)

    async def test_read_deduplication_uses_the_remaining_wire_content(self):
        raw = "token123. " * 450
        (self.cwd / "sample.txt").write_text(raw, encoding="utf-8")
        agent = await self.agent(['<tf-read id="1" path="sample.txt" />',
            '<tf-remember id="2">{"kind":"summary","text":"sample exists","evidence":"receipt:1"}</tf-remember>OK.',
            "Okay."], semantic=True)
        await agent.run("Read this file " + raw)
        await agent.run("Continue")
        wire = str(self.bodies[-1]["messages"])
        self.assertIn("模型摘要", wire)
        self.assertEqual(wire.count(raw), 1)
        self.assertNotIn("earlier retained message text", wire)

    async def test_native_fact_updates_respect_scheduled_and_managed_boundaries(self):
        agent = await self.agent(["Ready."], facts=True)
        agent.config.provider.enable_native_tools = True
        await agent.run("use compact output")
        self.assertIn("remember", agent._enabled_native_tool_names())
        args = {"kind":"fact", "text":"compact output"}
        agent.memory.scheduled = True
        failure = await agent._execute_traditional_result("remember", args, tool_id="sched")
        self.assertFalse(failure.success)
        agent.memory.scheduled = False
        result = await agent._execute_traditional_result("remember", args, tool_id="valid")
        self.assertTrue(result.success, result.error)
        self.assertIn("compact output", agent.memory.observation_block())
        agent.memory.set_access(dict(use=False, contribute=False))
        self.assertNotIn("remember", agent._enabled_native_tool_names())
        self.assertFalse((await agent._execute_traditional_result("remember", args, tool_id="off")).success)

    async def test_corrected_preference_does_not_resurface_in_original_exchange(self):
        first = await self.agent(['<tf-remember id="1">{"kind":"preference","text":"输出中文报告"}</tf-remember>好的。'],
                                 facts=True, conversations=True)
        await first.run("请记住输出中文报告")
        item = next(i for i in first.memory.catalog() if i["kind"] == "preference")
        first.memory.update(first.session_id, item["ref"], item["revision"], "correct", "输出英文报告")
        other = await self.agent(["OK"], facts=True, conversations=True)
        await other.run("报告语言")
        wire = str(self.bodies[-1]["messages"])
        self.assertIn("输出英文报告", wire)
        self.assertNotIn("输出中文报告", wire)
        self.assertIn("请记住输出中文报告", str(other.memory.catalog("输出中文报告")))

    async def test_native_cancelled_on_start_does_not_create_a_durable_fact(self):
        agent = await self.agent(["Okay."], facts=True)
        await agent.run("remember this user statement")
        def on_event(event):
            if event["type"] == "tool_started":
                asyncio.current_task().cancel()
        agent.events.sink = on_event
        task = asyncio.create_task(agent._execute_traditional_result(
            "remember", {"kind": "fact", "text": "user statement"}, tool_id="save"))
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(agent.context.records[-1].status, "cancelled")
        self.assertFalse(agent.memory.catalog())

    async def test_session_read_and_write_switches_are_independent_and_persistent(self):
        agent = await self.agent(["回答一", "回答二"], conversations=True, facts=True)
        home = self.home / "memory"
        home.mkdir(parents=True)
        (home / "MEMORY.md").write_text("fixed marker", encoding="utf8")
        with patch("src.cli.renderer.console.print"):
            handle_slash_command("/memory contribute off", agent)
        await agent.run("first")
        self.assertIn("fixed marker", str(self.bodies[-1]))
        self.assertEqual([i["kind"] for i in agent.memory.catalog()], ["file"])
        self.assertNotIn("tf-remember", agent.build_system_prompt())
        with self.assertRaises(ValueError):
            await agent._remember_tool({"kind": "fact", "text": "first"})
        agent.memory.set_access({"use": False, "contribute": True})
        await agent.run("second")
        self.assertNotIn("fixed marker", str(self.bodies[-1]))
        self.assertEqual(len(agent.memory.catalog("second")), 1)
        other = await self.agent(conversations=True)
        other.load_snapshot(agent.to_snapshot())
        self.assertEqual(other.memory.access(), {"use": False, "contribute": True})
        with self.assertRaises(ValueError):
            await other._recall_tool({"ref": "memory:search", "query": "second"})
        other.reset_session()
        self.assertEqual(other.memory.access(), {"use": True, "contribute": True})

    async def test_time_and_weighted_cache_comparison_exclude_missing_reports(self):
        agent = await self.agent(["A", "B", "C", "D"], time_context=True, cache_compare=True)
        path = self.home / "memory" / "MEMORY.md"
        path.parent.mkdir(parents=True)
        path.write_text("keep prefix", encoding="utf8")
        for i, counts in enumerate([(100, 20), (300, 180), (200, 0), None]):
            agent.memory.config.cache_layout = "prefix" if i < 2 else "tail"
            await agent.run(str(i))
            if counts:
                agent.usage.turns[-1].observe_usage(dict(prompt_tokens=counts[0], prompt_cache_hit_tokens=counts[1]))
        self.assertIn("距上次用户输入", str(self.bodies[-1]))
        self.assertIn("keep prefix", self.bodies[-1]["messages"][-1]["content"])
        self.assertEqual(len(self.bodies), 4)
        result = cache_report(agent)
        self.assertEqual([r["ratio"] for r in result["rows"]], [0.5, 0.0])
        self.assertEqual(result["rows"][1]["observed"], 1)
        self.assertNotIn("hidden-key", str(result))
        self.assertIn("+50.0", result["recommendation"])
        restored = await self.agent(cache_compare=True)
        restored.load_snapshot(agent.to_snapshot())
        self.assertEqual(result, cache_report(restored))

    async def test_desktop_workflow_bound_to_current_session(self):
        app = DesktopService()
        self.addAsyncCleanup(app.close)
        await app.dispatch("initialize", {"data_dir": str(self.root / "data"),
                           "config": {**self.options, "memory": {"facts": True}}})
        await app.dispatch("open_workspace", {"cwd": str(self.cwd)})
        sid = app.session_id
        await app.dispatch("memory_access", dict(session_id=sid, use=False, contribute=False))
        ref = (await app.dispatch("memory_fact", dict(session_id=sid, kind="fact", text="Alpha")))["ref"]
        row = app.agent.memory.catalog()[0]
        args = dict(session_id=sid, ref=ref, revision=row["revision"])
        preview = await app.dispatch("memory_share_preview", args)
        target = self.root / "other"
        target.mkdir()
        with self.assertRaisesRegex(ValueError, "预览"):
            await app.dispatch("memory_share", dict(args, target_cwd=str(target), text="Beta"))
        await app.dispatch("memory_share", dict(args, target_cwd=str(target), **preview))
        await app.dispatch("new_session")
        self.assertEqual(app.agent.memory.access(), {"use": True, "contribute": True})
        with self.assertRaises(ValueError):
            await app.dispatch("memory_access", {"session_id": sid})
        await app.dispatch("resume_session", {"session_id": sid})
        self.assertEqual(app.agent.memory.access(), {"use": False, "contribute": False})
        await app.dispatch("open_workspace", {"cwd": str(target)})
        item, = app.agent.memory.catalog()
        self.assertEqual((item["kind"], item["title"]), ("shared", "Alpha"))
