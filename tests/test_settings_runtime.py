"""Apply desktop settings to a real agent with only temporary inputs and mock transport."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.configuration import RUNTIME_CONFIG_FIELDS, redact_config
from src.desktop_service import DEFAULT_CONFIG, DesktopService
from src.parser import Command
from src.runtime import build_agent_config
from src.security import DEFAULT_ENV_PASSTHROUGH


class SettingsRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="tf-settings-"))).resolve()
        self.cwd = self.root / "work"
        self.cwd.mkdir()
        self.enterContext(patch.dict(os.environ, {
            "THINKFLOW_HOME": str(self.root / "home"), "THINKFLOW_PORTABLE_ROOT": "",
            "DEEPSEEK_API_KEY": "environment-search-secret", "IMAGE_TEST_TOKEN": "image-test-secret",
        }))
        self.events = []
        self.app = DesktopService(self.events.append)
        self.addAsyncCleanup(self.app.close)
        await self.app.dispatch("initialize", {"data_dir": str(self.root / "app"), "config": {
            "model": "fixture", "base_url": "https://offline.invalid/v1", "api_key": "model-test-secret",
        }})
        await self.app.open_workspace({"cwd": str(self.cwd)})

    async def test_template_and_runtime_fields_reach_agent_without_restart(self):
        sample = json.loads((Path(__file__).resolve().parents[1] / "config.example.json").read_text(encoding="utf-8"))
        self.assertFalse(set(sample) - DEFAULT_CONFIG.keys() - set(RUNTIME_CONFIG_FIELDS))
        self.assertTrue({"disable_system_prompt", "security", "verbose", "models", "model_preference",
                         "model_discovery"}.issubset(RUNTIME_CONFIG_FIELDS))
        sample["security_profile"] = sample["security"].pop("profile")
        DesktopService._validate_config({**DEFAULT_CONFIG, **sample})
        (self.cwd / "local.md").write_text("Project constraints", encoding="utf-8")
        sid = self.app.session_id
        await self.app.configure({
            "system_prompt": "Personal guidance", "disable_system_prompt": True,
            "context": {"files": ["local.md"]}, "verbose": True,
            "max_read_chars": 0, "max_retries": 0, "max_auto_continues": None, "max_consecutive_failures": 3,
            "enable_native_tools": True, "native_tools": ["read", "write"], "disabled_native_tools": ["write"],
            "tool_protocol": {"require_final_response": False, "allow_legacy_tags": True},
            "compaction": {"max_input_tokens": 12000, "prior_attachment_chars": 0},
            "interfaces": {"web": {"enabled": False}, "skills": {"enabled": False}},
        })
        agent = self.app.agent
        self.assertEqual(sid, self.app.session_id)
        self.assertIn("Project constraints", agent.build_system_prompt())
        self.assertNotIn("Personal guidance", agent.build_system_prompt())
        self.assertTrue(agent.config.verbose and agent.config.allow_legacy_tool_tags)
        self.assertFalse(agent.config.require_final_response)
        self.assertEqual(agent.config.compaction.max_input_tokens, 12000)
        self.assertEqual(agent.config.compaction.prior_attachment_chars, 0)
        self.assertEqual(agent.executor.max_read_chars, 0)
        self.assertEqual(agent._enabled_native_tool_names(), {"read"})
        self.assertFalse(agent.config.interfaces.web.enabled or agent.config.skills.enabled)
        self.app._on_agent_event(dict(type="parser_error", error_kind="missing_id"))
        self.assertTrue(any(e["type"] == "status_notice" and "missing_id" in e["message"] for e in self.events))
        await self.app.configure({"replace_runtime_config": True})
        self.assertIn("Personal guidance", self.app.agent.build_system_prompt())
        self.assertFalse(self.app.agent.config.verbose)
        self.assertEqual(self.app.agent.config.compaction.max_input_tokens, 0)
        self.assertTrue(self.app.agent.config.interfaces.web.enabled)

    async def test_switches_limit_permissions_and_report_only_effective_values(self):
        external = self.root / "external"
        external.mkdir()
        options = {"allowed_roots": [".", "../external"], "allow_sensitive_paths": True,
                   "approval_mode": "approve_all", "bash_policy": "unrestricted",
                   "env_passthrough": ["PATH", "IMAGE_TEST_TOKEN"], "bash_timeout_seconds": 3.5,
                   "max_bash_output_chars": 4200}
        state = await self.app.configure({"security_profile": "open", "security": options})
        self.assertEqual(state["effective_security"]["allowed_roots"], [str(self.cwd), str(external)])
        self.assertIn("IMAGE_TEST_TOKEN", self.app.agent.executor.security.command_env())
        self.assertNotIn("image-test-secret", json.dumps(state))
        for profile in ("read-only", "balanced"):
            result = (await self.app.configure({"security_profile": profile}))["effective_security"]
            self.assertEqual(result["read_only"], profile == "read-only")
            self.assertEqual(result["allowed_roots"], [str(self.cwd)])
            self.assertFalse(result["allow_sensitive_paths"])
            self.assertEqual(result["approval_mode"], "request_all")
            self.assertEqual(result["bash_policy"], "off" if profile == "read-only" else "safe")
            self.assertEqual(result["env_passthrough"], ["PATH"])
            self.assertEqual(result["bash_timeout_seconds"], 3.5)
            self.assertEqual(self.app.agent.executor.security.max_bash_output_chars, 4200)
            self.assertNotIn("IMAGE_TEST_TOKEN", self.app.agent.executor.security.command_env())
        state = await self.app.configure({"replace_runtime_config": True})
        self.assertEqual(state["effective_security"]["env_passthrough"], list(DEFAULT_ENV_PASSTHROUGH))
        self.assertEqual(state["effective_security"]["approval_mode"], "request_all")

    async def test_tighter_open_overrides_are_not_relaxed_for_goals_or_images(self):
        await self.app.configure({"security_profile": "open", "security": {
            "allowed_roots": [], "bash_policy": "off", "env_passthrough": []},
            "interfaces": {"image_generation": {"enabled": True, "provider": "command", "command": ["fake"],
                                                 "allow_outside_cwd": True}}})
        agent = self.app.agent
        with self.app._goal_scope():
            self.assertEqual(agent.executor.allowed_paths, [])
            self.assertEqual(agent.config.security.bash_policy, "off")
            self.assertEqual(agent.config.security.env_passthrough, [])
        with patch.object(agent.executor, "run_command") as invoke:
            for output in ("inside/f.png", "../outside/f.png"):
                result = await agent.interfaces.image_generate({"prompt": "fixture", "output_path": output})
                self.assertFalse(result.success)
                self.assertFalse((self.cwd / output).parent.exists())
            invoke.assert_not_called()

    async def test_stored_and_environment_search_credentials_are_distinct_and_redacted(self):
        web = {"deepseek_api_key": "search-test-secret", "deepseek_base_url": "https://search.invalid"}
        state = await self.app.configure({"interfaces": {"web": web}})
        self.assertTrue(state["config"]["has_deepseek_api_key"])
        self.assertFalse(state["config"]["has_deepseek_env_key"])
        self.assertNotIn("deepseek_api_key", state["config"]["interfaces"]["web"])
        self.assertNotIn(web["deepseek_api_key"], json.dumps(redact_config({"web": web})))
        self.assertEqual(self.app.agent.config.provider.api_key, "model-test-secret")
        self.assertEqual(self.app.agent.config.interfaces.web.deepseek_api_key, web["deepseek_api_key"])
        await self.app.configure({"interfaces": {"web": {"deepseek_base_url": "https://search.invalid"}}})
        with patch("src.interfaces.httpx.AsyncClient") as client:
            with self.assertRaisesRegex(RuntimeError, "DEEPSEEK_API_KEY"):
                await self.app.agent.interfaces._search_deepseek("test", 1, self.app.agent.config.interfaces.web)
            client.assert_not_called()
        state = await self.app.configure({"replace_runtime_config": True})
        self.assertFalse(state["config"]["has_deepseek_api_key"])
        self.assertTrue(state["config"]["has_deepseek_env_key"])
        secrets = ("search-test-secret", "model-test-secret", "environment-search-secret")
        self.app._on_agent_event({"type": "text_delta", "text": " ".join(secrets)})
        self.app._save()
        exposed = json.dumps([self.events, self.app.state(), self.app.store.load(), await self.app.dispatch("export_session")])
        for secret in secrets:
            self.assertNotIn(secret, exposed)

    async def test_manual_model_discovery_does_not_run_on_save_or_change_the_model(self):
        options = {"models": ["local", "also-remote"], "model_preference": ["first", "local"],
                   "model_discovery": {"enabled": False}}
        with patch("src.provider_diagnostics._request", return_value={"data": [
                {"id": "first"}, {"id": "also-remote"}, {"id": "last"}]}) as request:
            await self.app.configure(options)
            local = await self.app.dispatch("model_catalog")
            self.assertEqual(local["models"], options["models"])
            self.assertEqual(local["remote_models"], [])
            request.assert_not_called()
            await self.app.configure({"model_discovery": {"enabled": True, "path": "/list", "timeout_seconds": 3}})
            request.assert_not_called()
            result = await self.app.dispatch("model_catalog")
            self.assertEqual(request.await_args.args[1:], ("GET", "/list"))
            self.assertEqual(result["models"], ["first", "local", "also-remote", "last"])
            self.assertEqual(result["remote_models"], ["also-remote", "first", "last"])
            self.assertEqual(self.app.agent.config.provider.model, "fixture")

    async def test_native_execution_obeys_explicit_lists_without_restricting_streamed_writes(self):
        await self.app.configure({
            "enable_native_tools": True, "native_tools": ["read", "lookup"], "disabled_native_tools": ["lookup"],
            "interfaces": {"custom_tools": [{"name": "lookup", "command": ["fixture"]}]},
        })
        agent = self.app.agent
        with patch.object(agent, "approval_handler") as approval, patch.object(agent.executor, "run_command") as run:
            for name, args in (("touch", {"path": "blocked.txt"}), ("lookup", {})):
                denied = await agent._execute_traditional_result(name, args, tool_id=f"blocked_{name}")
                self.assertFalse(denied.success)
                self.assertIn("disabled", denied.error)
            approval.assert_not_called()
            run.assert_not_called()
        self.assertFalse((self.cwd / "blocked.txt").exists())
        agent.config.provider.native_tools = []
        agent.config.provider.disabled_native_tools = ["touch"]
        denied = await agent._execute_traditional_result("touch", {"path": "blocked.txt"}, tool_id="denied")
        self.assertFalse(denied.success)
        streamed = await agent._execute_command(Command("1", "touch", path="streamed.txt"))
        self.assertTrue(streamed.success)
        self.assertTrue((self.cwd / "streamed.txt").exists())
        agent.config.provider.disabled_native_tools = []
        self.assertNotIn("touch", agent._enabled_native_tool_names())
        default = await agent._execute_traditional_result("touch", {"path": "compatible.txt"}, tool_id="default")
        self.assertTrue(default.success)
        self.assertTrue((self.cwd / "compatible.txt").exists())

    async def test_model_and_web_credentials_are_sent_to_distinct_mock_origins(self):
        await self.app.configure({
            "model_discovery": {"path": "/catalog", "timeout_seconds": 2.75},
            "interfaces": {"web": {"deepseek_base_url": "https://search.invalid", "deepseek_api_key": "search-fixture"}},
        })
        requests = []

        def reply(request):
            requests.append(request)
            return httpx.Response(200, json={"data": [{"id": "found"}], "results": []})

        original = httpx.AsyncClient
        with patch("httpx.AsyncClient", side_effect=lambda **kwargs: original(
                transport=httpx.MockTransport(reply), **kwargs)):
            self.assertEqual((await self.app.dispatch("model_catalog"))["models"], ["found"])
            web = self.app.agent.config.interfaces.web
            await self.app.agent.interfaces._search_deepseek("fixture", 1, web)
        catalog, search = requests
        self.assertEqual(str(catalog.url), "https://offline.invalid/v1/catalog")
        self.assertEqual(catalog.extensions["timeout"]["read"], 2.75)
        self.assertEqual(catalog.headers["Authorization"], "Bearer model-test-secret")
        self.assertEqual(str(search.url), "https://search.invalid/v1/tools/search")
        self.assertEqual(search.headers["Authorization"], "Bearer search-fixture")

    async def test_rejected_settings_keep_current_agent_and_secrets(self):
        previous, agent = copy.deepcopy(self.app.config), self.app.agent
        for options in (
            {"security": {"read_only": False}}, {"security": {"profile": "open"}},
            {"security": {"approval_mode": "never"}}, {"security": {"bash_policy": "allow"}},
            {"security": {"bash_timeout_seconds": float("nan")}}, {"security": {"allowed_roots": "."}},
            {"security": {"env_passthrough": ["NAME=value"]}}, {"max_retries": -1},
            {"max_auto_continues": False}, {"max_consecutive_failures": -1}, {"retry_backoff_seconds": -1},
            {"unknown_option": True}, {"compaction": {"max_item_chars": 0}}, {"memory": {"files": [None]}},
            {"tool_protocol": {"require_final_response": "true"}}, {"model_discovery": {"path": "//other.invalid"}},
            {"model_discovery": {"path": "/models?key=secret"}}, {"model_discovery": {"timeout_seconds": 0}},
            {"interfaces": {"web": {"allow_private_hosts": "yes"}}},
            {"interfaces": {"web": {"deepseek_base_url": "https://example.invalid/?secret=1"}}},
            {"interfaces": {"image_generation": {"provider": "command", "enabled": True}}},
            {"interfaces": {"custom_tools": [{"name": "write", "command": ["fake"]}]}},
            {"interfaces": {"plugins": ["missing-folder"]}}, {"disable_system_prompt": 1},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                await self.app.configure(options)
            self.assertIs(self.app.agent, agent)
            self.assertEqual(self.app.config, previous)

    async def test_cli_preserves_explicit_non_desktop_security_and_relative_paths(self):
        runtime = build_agent_config({"security": {"profile": "balanced", "allowed_roots": ["../external"],
                                                   "approval_mode": "auto", "allow_sensitive_paths": True},
                                      "context": {"files": "guide.md"}, "native_tools": "read"},
                                     system_prompt="", cwd=str(self.cwd))
        self.assertTrue(runtime.security.allow_sensitive_paths)
        self.assertEqual(runtime.security.approval_mode, "auto")
        self.assertEqual(runtime.security.normalized_roots(runtime.cwd), [str(self.root / "external")])
        self.assertEqual(runtime.provider.native_tools, ["read"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
