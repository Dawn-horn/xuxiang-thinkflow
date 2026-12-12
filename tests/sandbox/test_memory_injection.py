"""Exercise per-turn memory injection through the agent's actual HTTP client."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.runtime import create_agent

if __package__:
    from .mock_server import capture_requests
else:
    from mock_server import capture_requests


class MemoryInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_request_gets_one_fresh_memory_block(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thinkflow-injection-")))
        home, work = root / "home", root / "work"
        self.enterContext(patch.dict(os.environ, {
            "THINKFLOW_HOME": str(home), "THINKFLOW_PORTABLE_ROOT": "",
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
        }))
        work.mkdir()
        memory = home / "memory" / "MEMORY.md"
        memory.parent.mkdir(parents=True)
        first = "规则A：始终用中文回答。"
        added = "规则B：新增的第二规则。"
        memory.write_text(first, encoding="utf-8")

        url, requests = self.enterContext(capture_requests())
        config = {
            "provider": "openai", "base_url": url, "api_key": "fixture", "model": "mock-model",
            "memory": {"enabled": True, "every_turn": True, "max_chars": 6000},
            "max_retries": 0,
        }
        agent = create_agent(config, system_prompt="test", cwd=str(work), event_sink=lambda _: None)
        self.addAsyncCleanup(agent.close)
        for index in range(1, 4):
            if index == 2:
                memory.write_text(first + "\n" + added, encoding="utf-8")
            await agent.run(f"问题{index}")
            self.assertFalse(agent.last_error, agent.last_error)
            self.assertEqual(len(requests), index)
            messages = json.dumps(requests[-1]["messages"], ensure_ascii=False)
            self.assertEqual(messages.count("[CURRENT MEMORY"), 1)
            self.assertEqual(messages.count(first), 1)
            self.assertEqual(messages.count(added), 0 if index == 1 else 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
