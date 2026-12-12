"""Drive the desktop scheduler explicitly, with a fixed clock and an in-process model."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.agent_loop import AgentLoop
from src.desktop_service import DesktopService


class GoalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thinkflow-goals-"))).resolve()
        self.work = root / "work"
        self.work.mkdir()
        self.data = root / "data"
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(root / "home")}))
        self.now = 1800000000
        self.enterContext(patch("src.desktop_service.time", SimpleNamespace(time=lambda: self.now)))
        self.calls = []
        self.scheduled = []
        self.replies = []
        self.url = "http://127.0.0.1:1"
        self.enterContext(patch.object(AgentLoop, "_new_http_client", side_effect=lambda:
            httpx.AsyncClient(base_url=self.url, transport=httpx.MockTransport(self.respond))))
        await self.start()

    def respond(self, request):
        self.calls.append(json.loads(request.content))
        self.scheduled.append(self.service.agent.memory.scheduled)
        text = self.replies.pop(0) if self.replies else "Checked."
        frame = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
        return httpx.Response(200, content=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n")

    async def start(self, **config):
        self.service = DesktopService()
        self.addAsyncCleanup(self.service.close)
        await self.service.dispatch("initialize", {"data_dir": str(self.data),
            "config": dict(base_url=self.url, model="fixture", api_key="fixture-key", max_retries=0, **config)})
        await self.service.dispatch("open_workspace", {"cwd": str(self.work)})

    async def call(self, method, **params):
        return await self.service.dispatch(method, dict(session_id=self.service.session_id, **params))

    async def goal(self, **params):
        defaults = dict(title="Review the build", stop_condition="The local check passes", due_at=self.now)
        state = await self.call("goals_create", **{**defaults, **params})
        return state["goals"][-1]

    async def finish(self):
        await asyncio.wait_for(self.service.task, timeout=5)
        return (await self.call("goals_list"))["goals"][0]

    async def test_defaults_role_binding_fork_reset_and_legacy_snapshot(self):
        view = self.service.state()["assistant"]
        self.assertFalse(view["goals_enabled"] or view["roles_enabled"])
        with self.assertRaises(ValueError):
            await self.goal()
        with self.assertRaises(ValueError):
            await self.call("roles_save", name="Reviewer", prompt="Short answers")
        await self.service.configure({"roles_enabled": True})
        session = self.service.session_id
        system = self.service.agent.build_system_prompt()
        view = await self.call("roles_save", name="Reviewer", prompt="Short answers")
        role = view["role_id"]
        self.assertTrue(self.service.agent.build_system_prompt().startswith(system))
        self.assertIn("Short answers", self.service.agent.build_system_prompt())
        self.assertEqual(self.service.agent.config.security.approval_mode, "request_all")
        await self.call("roles_save", id=role, name="Editor", prompt="Formal answers")
        await self.service.configure({"roles_enabled": False})
        self.assertEqual(system, self.service.agent.build_system_prompt())
        await self.service.configure({"roles_enabled": True, "goals_enabled": True})
        self.assertIn("Formal answers", self.service.agent.build_system_prompt())
        await self.goal()
        fork = await self.service.dispatch("fork_session")
        self.assertEqual(fork["assistant"]["goals"], [])
        self.assertEqual(fork["assistant"]["roles"], [])
        with self.assertRaises(ValueError):
            await self.service.dispatch("goals_tick", {"session_id": session})
        await self.service.dispatch("resume_session", {"session_id": session})
        self.assertEqual((await self.call("roles_list"))["role_id"], role)
        await self.call("roles_select", id="")
        self.assertEqual(system, self.service.agent.build_system_prompt())
        await self.call("roles_select", id=role)
        await self.call("roles_delete", id=role)
        self.assertEqual(system, self.service.agent.build_system_prompt())
        original = self.service.store.load()
        del original["desktop"]["assistant"]
        self.service.store.save(original)
        await self.service.dispatch("resume_session", {"session_id": session})
        self.assertEqual((await self.call("goals_list"))["goals"], [])
        self.assertFalse(self.calls)

    async def test_reminders_do_not_execute_and_overdue_intervals_coalesce(self):
        await self.service.configure({"goals_enabled": True})
        goal = await self.goal(interval_minutes=2, max_runs=2)
        self.assertEqual(goal["mode"], "remind")
        self.assertTrue((await self.call("goals_tick"))["goals"][0]["due"])
        await self.call("goals_update", id=goal["id"], action="pause")
        self.now += 1200
        self.assertFalse((await self.call("goals_tick"))["goals"][0]["due"])
        await self.call("goals_update", id=goal["id"], action="resume")
        first = (await self.call("goals_update", id=goal["id"], action="ack"))["goals"][0]
        self.assertEqual((first["runs"], first["next_at"]), (1, self.now + 120))
        with self.assertRaises(ValueError):
            await self.call("goals_update", id=goal["id"], action="ack")
        self.now += 120
        last = (await self.call("goals_update", id=goal["id"], action="ack"))["goals"][0]
        self.assertEqual((last["status"], last["runs"], last["next_at"]), ("completed", 2, None))
        self.assertEqual(self.service.input_commands, [])
        self.assertFalse(self.calls)

    async def test_atomic_admission_concurrent_ticks_and_restart(self):
        await self.service.configure({"goals_enabled": True})
        goal = await self.goal(mode="auto")
        with patch.object(self.service.store, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                await self.call("goals_tick")
        self.assertEqual(self.service.state()["assistant"]["goals"][0]["runs"], 0)
        self.assertFalse(self.service.input_commands)
        results = await asyncio.gather(*(self.call("goals_tick") for _ in range(5)))
        self.assertEqual(sum(item["changed"] for item in results), 1)
        final = await self.finish()
        self.assertEqual(self.scheduled, [True])
        self.assertFalse(self.service.agent.memory.scheduled)
        command = f"goal_{goal['id']}_1"
        self.assertEqual(final["last_command_id"], command)
        self.assertEqual(final["stop_reason"], "limit")
        await self.service.close()
        await self.start(goals_enabled=True)
        self.assertFalse((await self.call("goals_tick"))["changed"])
        receipt = (await self.call("get_input_receipt", command_id=command))["receipt"]
        self.assertEqual(receipt["status"], "completed")
        self.assertIn(goal["stop_condition"], receipt["prompt"])
        self.assertEqual(len(self.calls), 1)

    async def test_restored_pending_waits_for_explicit_resume_and_feature_switch(self):
        await self.service.configure({"goals_enabled": True})
        goal = await self.goal()
        with patch.object(self.service, "_schedule_queue"):
            await self.call("goals_update", id=goal["id"], action="run")
        await self.service.close()
        await self.start()
        self.assertTrue(self.service.queue_paused)
        await self.service.dispatch("resume_queue")
        self.assertIsNone(self.service.task)
        await self.service.configure({"goals_enabled": True})
        self.assertFalse((await self.call("goals_tick"))["changed"])
        await self.service.dispatch("resume_queue")
        self.assertEqual((await self.finish())["runs"], 1)
        self.assertEqual(len(self.calls), 1)

    async def test_only_current_execution_evidence_can_stop_a_repeating_goal(self):
        await self.service.configure({"goals_enabled": True})
        goal = await self.goal(mode="auto", interval_minutes=5, max_runs=4)
        (self.work / "check.txt").write_text("ok", encoding="utf-8")

        def plan(n, evidence, tool_id):
            step = dict(id=f"goal_{goal['id']}_{n}", title="Check", status="completed",
                        acceptance=goal["stop_condition"], evidence=[evidence])
            data = json.dumps(dict(explanation="verified", steps=[step]))
            return f'<tf-update_plan id="{tool_id}">{data}</tf-update_plan>Checked.'

        self.replies.extend(['<tf-read id="1" path="check.txt" />', "All complete.",
                             plan(2, "1", 2), '<tf-read id="3" path="check.txt" />', plan(3, "3", 4)])
        for attempt in (1, 2, 3):
            await self.call("goals_tick")
            item = await self.finish()
            self.assertEqual(item["runs"], attempt)
            self.assertEqual(item["status"], "active" if attempt < 3 else "completed")
            self.now += 300
        self.assertEqual(item["stop_reason"], "condition")
        self.assertFalse((await self.call("goals_tick"))["changed"])

    async def test_goal_respects_pause_busy_approval_and_cancel(self):
        await self.service.configure({"goals_enabled": True, "security_profile": "open"})
        await self.goal(mode="auto", interval_minutes=1, max_runs=3)
        await self.service.dispatch("pause_queue")
        self.assertFalse((await self.call("goals_tick"))["changed"])
        await self.service.dispatch("resume_queue")
        self.replies.append('<tf-bash id="1" cmd="echo fixture" />')
        with patch.object(self.service.agent.executor, "_bash") as execute:
            await self.call("goals_tick")
            async with asyncio.timeout(5):
                while not self.service.pending_approval:
                    await asyncio.sleep(0.01)
            self.assertTrue(self.service.agent.memory.scheduled)
            self.now += 600
            self.assertFalse((await self.call("goals_tick"))["changed"])
            await self.service.dispatch("cancel")
            execute.assert_not_called()
        self.assertFalse(self.service.agent.memory.scheduled)
        item = (await self.call("goals_list"))["goals"][0]
        # The interrupted tool intent is deliberately left for the usual recovery review.
        self.assertEqual((item["runs"], item["status"], item["last_status"]), (1, "paused", "interrupted"))
        self.assertEqual(self.service.agent.config.security.approval_mode, "approve_all")
        self.assertTrue(self.service.queue_paused)

    async def test_manual_completion_archival_and_failed_edits(self):
        await self.service.configure({"goals_enabled": True, "roles_enabled": True})
        goal = await self.goal(mode="auto", interval_minutes=10, max_runs=5)
        await self.call("update_session", archived=True)
        self.assertFalse((await self.call("goals_tick"))["changed"])
        await self.call("update_session", archived=False)
        with patch.object(self.service.store, "save", side_effect=OSError("no space")):
            with self.assertRaises(OSError):
                await self.call("goals_update", id=goal["id"], action="complete")
            with self.assertRaises(OSError):
                await self.call("roles_save", name="Keeper", prompt="Use notes")
        self.assertEqual(self.service.state()["assistant"]["goals"][0]["status"], "active")
        self.assertFalse(self.service.agent.role_prompt)
        await self.call("roles_save", name="Keeper", prompt="Use notes")
        await self.call("goals_update", id=goal["id"], action="complete")
        await self.service.close()
        await self.start(goals_enabled=True, roles_enabled=True)
        view = await self.call("goals_tick")
        self.assertEqual(view["goals"][0]["stop_reason"], "manual")
        self.assertIn("Use notes", self.service.agent.build_system_prompt())
        self.assertFalse(self.calls)
        self.assertFalse((await self.call("goals_update", id=goal["id"], action="delete"))["goals"])

    async def test_restart_does_not_replay_uncertain_run(self):
        await self.service.configure({"goals_enabled": True})
        await self.goal(mode="auto", interval_minutes=1, max_runs=2)
        with patch.object(self.service, "_schedule_queue"):
            await self.call("goals_tick")
        command = self.service.input_commands[-1]
        self.service._begin_run(command["prompt"], command)
        await self.service.close()
        self.now += 3600
        await self.start(goals_enabled=True)
        view = await self.call("goals_tick")
        self.assertEqual(view["goals"][0]["last_status"], "interrupted")
        self.assertEqual(view["goals"][0]["status"], "paused")
        await self.service.dispatch("resume_queue")
        self.assertFalse((await self.call("goals_tick"))["changed"])
        self.assertFalse(self.calls)

    async def test_stale_project_tick_and_cross_workspace_file_write_are_rejected(self):
        await self.service.configure({"goals_enabled": True, "security_profile": "open"})
        original = self.service.session_id
        await self.goal(mode="auto")
        other = self.work.parent / "second"
        other.mkdir()
        await self.service.dispatch("open_workspace", {"cwd": str(other)})
        with self.assertRaises(ValueError):
            await self.service.dispatch("goals_tick", {"session_id": original})
        self.assertFalse((await self.call("goals_tick"))["changed"])
        self.assertFalse(self.calls)
        await self.service.dispatch("open_workspace", {"cwd": str(self.work), "session_id": original})
        self.replies.extend(['<tf-touch id="1" path="../second/foreign.txt" />', "Blocked."])
        await self.call("goals_tick")
        await self.finish()
        self.assertFalse((other / "foreign.txt").exists())
        self.assertIn("允许范围", self.service.agent.context.records[0].error)
        self.assertIsNone(self.service.agent.executor.allowed_paths)
        self.assertEqual(self.service.agent.config.security.approval_mode, "approve_all")
        await self.service.configure({"security_profile": "read-only"})
        await self.goal(mode="auto")
        self.replies.extend(['<tf-touch id="2" path="inside.txt" />', "Blocked."])
        await self.call("goals_tick")
        await self.finish()
        self.assertFalse((self.work / "inside.txt").exists())
        self.assertTrue(self.service.agent.config.security.read_only)

    async def test_terminal_save_failure_suspends_future_runs(self):
        await self.service.configure({"goals_enabled": True})
        await self.goal(mode="auto", interval_minutes=1, max_runs=2)
        save = self.service.store.save

        def save_until_terminal(*args, **options):
            if options.get("history"):
                raise OSError("no space")
            return save(*args, **options)

        with patch.object(self.service.store, "save", side_effect=save_until_terminal):
            await self.call("goals_tick")
            item = await self.finish()
        self.assertEqual((item["status"], item["stop_reason"]), ("paused", "interrupted"))
        self.now += 120
        await self.service.dispatch("resume_queue")
        self.assertFalse((await self.call("goals_tick"))["changed"])
        self.assertEqual(len(self.calls), 1)

    async def test_invalid_schedules_and_permissions_cannot_be_smuggled_in(self):
        await self.service.configure({"goals_enabled": True, "roles_enabled": True})
        for fields in (dict(max_runs=2), dict(max_runs=True), dict(mode="silent"), dict(due_at=float("nan")),
                       dict(interval_minutes=-1), dict(stop_condition=""), dict(security_profile="open")):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                await self.goal(**fields)
        with self.assertRaises(ValueError):
            await self.call("roles_save", name="Override", prompt="ok", security_profile="open")
        with self.assertRaises(ValueError):
            await self.call("goals_tick", now=self.now + 1000)
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main(verbosity=2)
