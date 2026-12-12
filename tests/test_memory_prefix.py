"""Dynamic history stays with its originating user input in the provider request."""
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from src.agent_loop import AgentConfig, AgentLoop
from src.memory_inject import MemoryConfig
from src.message_projection import ANTHROPIC_THINKING_SOURCE
from src.provider import ProviderConfig
from test_stream_state import Wire


def native_batch(protocol, ids):
    if protocol == "openai":
        calls = [{"id": i, "type": "function", "function": {"name": "read", "arguments": "{}"}} for i in ids]
        return [{"role": "assistant", "content": None, "tool_calls": calls},
                *({"role": "tool", "tool_call_id": i, "content": "result-" + i} for i in ids)]
    return [{"role": "assistant", "content": [
                {"type": "tool_use", "id": i, "name": "read", "input": {}} for i in ids]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": i, "content": "result-" + i} for i in ids]}]


class MemoryPrefixTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thinkflow-prefix-")))
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(self.root / "home")}))
        self.fixed = self.root / "home" / "memory" / "MEMORY.md"
        self.fixed.parent.mkdir(parents=True)
        self.fixed.write_bytes(b"FIXED")

        def search(store, session, query, refs):
            refs.append("memory:fixture:" + query)
            return "RELATED-" + query

        self.search = self.enterContext(patch("src.memory_inject.related_work", side_effect=search))

    def agent(self, protocol="openai", steering=None):
        config = AgentConfig(cwd=str(self.root), memory=MemoryConfig(auto_sediment=False),
                             provider=ProviderConfig(format=protocol, model="fixture", max_tokens=2048,
                                                     enable_native_tools=False))
        agent = AgentLoop(config, event_sink=lambda _: None, steering_source=steering)
        self.addAsyncCleanup(agent.close)
        return agent

    async def run_script(self, agent, prompt, answers):
        bodies = []

        def respond(request):
            bodies.append(json.loads(request.content))
            return httpx.Response(200, stream=Wire([answers[len(bodies) - 1]], agent.config.provider.format))

        await agent.client.aclose()
        agent.client = httpx.AsyncClient(base_url="http://fixture", transport=httpx.MockTransport(respond))
        await agent.run(prompt)
        self.assertEqual(len(bodies), len(answers))
        return [body["messages"] for body in bodies]

    async def test_consecutive_tool_requests_reuse_the_full_earlier_prefix(self):
        (self.root / "source").write_bytes(b"file evidence")
        for protocol in ("openai", "anthropic"):
            with self.subTest(protocol=protocol):
                self.search.reset_mock()
                agent = self.agent(protocol)
                calls = await self.run_script(agent, "original", [
                    '<tf-read id="1" path="source" />', '<tf-read id="2" path="source" />', "Done."])
                self.assertEqual(self.search.call_count, 1)
                for before, after in zip(calls, calls[1:]):
                    self.assertEqual(before, after[:len(before)])
                for messages in calls:
                    self.assertEqual(json.dumps(messages).count("RELATED-original"), 1)
                    self.assertEqual(json.dumps(messages).count("FIXED"), 1)
                for turn in agent.usage.turns:
                    self.assertEqual(turn.memory_refs[-1], "memory:fixture:original")
                self.assertNotIn("RELATED-", json.dumps(agent.to_snapshot()))
                following, = await self.run_script(agent, "next", ["Done."])
                self.assertNotIn("RELATED-original", json.dumps(following))
                self.assertIn("RELATED-next", following[-1]["content"])
                self.assertEqual(self.search.call_count, 2)

    async def test_protocol_switch_and_runtime_expansion_preserve_native_pairs_and_read_tracking(self):
        for origin, target in (("openai", "anthropic"), ("anthropic", "openai")):
            with self.subTest(target=target):
                agent = self.agent(target)
                # The first message vanishes and the second expands. Each batch
                # converts between two and three messages across the protocols.
                agent.messages = [
                    {"role": "assistant", "content": [{"type": "thinking", "thinking": "hidden"}],
                     ANTHROPIC_THINKING_SOURCE: "other"},
                    {"role": "assistant", "content": "old", "_thinkflow_runtime": "saved status"},
                    *native_batch(origin, ["a", "b"])]
                agent.conversation.record_request(len(agent.messages), "same", "same")
                agent.messages.extend([
                    {"role": "user", "content": "same", "_thinkflow_reads": [{"id": "r", "start": 0, "end": 4}]},
                    *native_batch(origin, ["c", "d"]), {"role": "user", "content": "same"}])
                saved = copy.deepcopy(agent.messages)
                reads = set()
                result = agent.build_request_body("protocol", delivered_reads=reads)
                self.assertEqual(reads, {"r"})
                self.assertEqual(agent.messages, saved)
                self.assertNotIn("_thinkflow_", json.dumps(result))
                self.assertNotIn("hidden", json.dumps(result))
                self.assertEqual(result.get("system") or result["messages"][0]["content"], "protocol")
                messages = result["messages"]
                self.assertEqual(json.dumps(messages).count("RELATED-same"), 1)
                current = messages.index({"role": "user", "content": "same\n\nRELATED-same"})
                self.assertNotIn("RELATED", messages[-1]["content"])
                for pair, ids in ((messages[:current], ["a", "b"]), (messages[current + 1:-1], ["c", "d"])):
                    if target == "openai":
                        self.assertEqual([c["id"] for c in pair[-3]["tool_calls"]], ids)
                        self.assertEqual([m["tool_call_id"] for m in pair[-2:]], ids)
                    else:
                        self.assertEqual([c["id"] for c in pair[-2]["content"]], ids)
                        self.assertEqual([r["tool_use_id"] for r in pair[-1]["content"]], ids)

    async def test_latest_steering_input_survives_compaction_and_restore(self):
        pending = [{"prompt": "extra"}, {"prompt": "last\nattachment", "user_request": "last"}]

        async def steer():
            batch, pending[:] = list(pending), []
            return batch

        agent = self.agent(steering=steer)
        first, second = await self.run_script(agent, "start", ["Done.", "Updated."])
        self.assertIn("RELATED-start", first[-1]["content"])
        self.assertNotIn("RELATED-start", json.dumps(second))
        self.assertIn("last\nattachment\n\nRELATED-last", second[-1]["content"])
        self.assertEqual([call.args[2] for call in self.search.call_args_list], ["start", "last"])
        agent.config.compaction.keep_recent_messages = 1
        agent.messages.extend({"role": "assistant", "content": "progress"} for _ in range(6))
        self.assertTrue(agent.compact(force=True).changed)
        snapshot = agent.to_snapshot()
        self.assertNotIn("RELATED-", json.dumps(snapshot))
        restored = self.agent("anthropic")
        restored.load_snapshot(snapshot)
        self.fixed.write_bytes(b"REFRESHED")
        for current in (agent, restored):
            messages = current.build_request_body("protocol")["messages"]
            self.assertIn("REFRESHED", json.dumps(messages))
            self.assertEqual(json.dumps(messages).count("RELATED-"), 1)
            self.assertIn({"role": "user", "content": "last\nattachment\n\nRELATED-last"}, messages)

    async def test_unmapped_input_never_falls_back_to_a_tool_or_generated_user_observation(self):
        agent = self.agent("anthropic")
        agent.messages = [*native_batch("anthropic", ["call"]), {"role": "user", "content": "same"}]
        ref = agent.conversation.record_request(1, "same", "same")
        for positions in ({}, {1: ref}, {8: ref}):
            agent.conversation.request_positions = positions
            body = agent.build_request_body("protocol")
            self.assertIn("FIXED", json.dumps(body))
            self.assertNotIn("RELATED-", json.dumps(body))
        self.search.assert_not_called()

    async def test_no_matches_is_identical_to_disabled_memory(self):
        self.fixed.unlink()
        self.search.side_effect = None
        self.search.return_value = ""
        for protocol in ("openai", "anthropic"):
            agent = self.agent(protocol)
            agent.conversation.record_request(0, "question", "question")
            agent.messages = [{"role": "user", "content": "question"}, *native_batch(protocol, ["call"])]
            refs = ["stale"]
            body = agent.build_request_body("protocol", memory_refs=refs)
            self.assertEqual(refs, [])
            agent.memory.config.enabled = False
            self.assertEqual(body, agent.build_request_body("protocol"))
