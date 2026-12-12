"""Request-time memory previews and bounded reads of their original sources."""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.memory import MemoryConfig, MemoryStore
from src.memory.inject import (MEMORY_FOOTER, MEMORY_HEADER, default_memory_files,
                               inject_memory_observation)


class MemorySourceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="thinkflow-memory-")))
        self.enterContext(patch.dict(os.environ, {"THINKFLOW_HOME": str(root / "home")}))
        self.workspace = root / "work"
        self.store = MemoryStore(MemoryConfig(), str(self.workspace))
        self.global_file, self.local_file = default_memory_files(str(self.workspace))
        for file in (self.global_file, self.local_file):
            file.parent.mkdir(parents=True)

    def test_global_and_project_both_get_space_and_shorter_file_returns_unused_space(self):
        self.store.config.max_chars = 180
        self.global_file.write_bytes(b"G" * 500)
        self.local_file.write_bytes(b"P" * 500)
        refs = []
        text = self.store.read_text(refs=refs)
        self.assertLessEqual(len(text), 180)
        self.assertIn("G" * 55, text)
        self.assertIn("P" * 55, text)
        self.assertRegex(refs[0], r"^memory:g:[a-f0-9]{16}$")
        self.assertRegex(refs[1], r"^memory:p:[a-f0-9]{16}$")
        self.assertNotIn(str(self.workspace.parent), text)
        self.local_file.write_bytes(b"short")
        text = self.store.read_text()
        self.assertIn("G" * 110, text)
        self.assertIn("short", text)
        self.store.config.max_chars = 5
        refs = []
        self.assertEqual(self.store.read_text(refs=refs), "…")
        self.assertEqual(refs, [])

    def test_compact_view_keeps_code_and_indentation_and_both_originals(self):
        code = "````txt\n- example\n- example\n\n\n```\n    indent\n````"
        raw = "\n- 中文\n- 中文\n- next  \n\n\n\n" + code + "\n"
        self.global_file.write_bytes(raw.encode())
        self.local_file.write_bytes(raw.replace("\n", "\r\n").encode())
        refs = []
        block = self.store.observation_block(refs=refs)
        self.assertTrue(block.startswith(MEMORY_HEADER + "\n"))
        self.assertTrue(block.endswith("\n" + MEMORY_FOOTER))
        self.assertEqual(block.count("- 中文"), 1)
        self.assertEqual(block.count(code), 1)
        self.assertIn("- next  \n\n" + code, block)
        self.assertEqual(len(refs), 2)
        for ref, original in zip(refs, (raw, raw.replace("\n", "\r\n"))):
            self.assertIn(ref, block)
            self.assertEqual(self.store.recall(ref).split("\n", 1)[1], original)

    def test_clipping_keeps_complete_lines_and_never_opens_a_partial_fence(self):
        self.store.config.max_chars = 95
        for marker in ("```", "~~~~"):
            with self.subTest(marker=marker):
                opening = f"{marker}python\n" + "print(42)\n" * 20 + marker
                self.global_file.write_bytes(("first rule\n" + opening).encode())
                text = self.store.read_text()
                self.assertIn("first rule\n…", text)
                self.assertNotIn(marker, text)
                self.global_file.write_bytes(opening.encode())
                self.assertNotIn(marker, self.store.read_text())
        self.global_file.write_bytes(b"first rule\nsecond rule " + b"!" * 150)
        self.assertNotIn("second rule", self.store.read_text())
        self.store.config.max_chars = 0
        self.assertIn("!" * 150, self.store.read_text())

    def test_preserve_continuations_and_scope_when_previewing_repeated_bullets(self):
        original = "- task\n- task\n  nested detail\n\n# Reminder\n- last\n- last\n"
        self.global_file.write_bytes(original.encode())
        self.local_file.write_bytes(b"- last\n- extra\n")
        text = self.store.read_text()
        self.assertIn("- task\n- task\n  nested detail", text)
        self.assertEqual(text.count("- last"), 2)

    def test_hash_covers_omitted_tail_and_ranges_use_original_unicode_offsets(self):
        self.store.config.max_chars = 90
        original = "1\r\n" * 80 + "尾部 甲乙丙\n"
        self.local_file.write_bytes(original.encode())
        refs = []
        block = self.store.observation_block(refs=refs)
        self.assertNotIn("尾部", block)
        self.assertEqual(block, self.store.observation_block())
        ref, = refs
        self.assertIn("尾部 甲乙丙", self.store.recall(ref, query="甲乙"))
        self.assertIn("\n甲乙\n", self.store.recall(ref, original.index("甲"), 2))
        self.local_file.write_bytes((original + "changed").encode())
        self.assertNotIn(ref, self.store.observation_block())
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.recall(ref)
        self.local_file.unlink()
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.store.recall(ref)

    def test_only_configured_sources_are_reachable(self):
        self.global_file.write_bytes(b"global")
        old = []
        self.store.observation_block(refs=old)
        custom = self.workspace / "custom.md"
        custom.write_bytes(b"extra")
        self.store.config.files = ["absent", "custom.md", str(self.local_file)]
        refs = []
        block = self.store.observation_block(refs=refs)
        self.assertNotIn("global", block)
        self.assertEqual(len(refs), 1)
        self.assertTrue(refs[0].startswith("memory:2:"))
        self.assertIn("extra", self.store.recall(refs[0]))
        for ref in (old[0], "memory:../custom.md:1234567890abcdef", "memory:2:abcd", None):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.store.recall(ref)
        self.store.config.enabled = False
        self.assertEqual(self.store.observation_block(), "")
        with self.assertRaisesRegex(ValueError, "disabled"):
            self.store.recall(refs[0])

    def test_empty_files_and_history_budget_settings(self):
        self.global_file.write_bytes(b"\n   \n")
        self.assertEqual(self.store.observation_block(), "")
        self.assertEqual(MemoryConfig.from_config({}).recall_chars, 800)
        config = MemoryConfig.from_config({"memory": {"recall_chars": 0, "every_turn": False}})
        self.assertEqual(config.recall_chars, 0)
        self.assertFalse(config.every_turn)
        for invalid in (-1, False, 1.5):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "memory.recall_chars"):
                MemoryConfig.from_config({"memory": {"recall_chars": invalid}})


class MemoryProjectionTests(unittest.TestCase):
    def test_first_text_prefix_is_stable_without_changing_system_or_history(self):
        history = [{"role": "system", "content": "protocol"}, {"role": "user", "content": "first"}]
        original = copy.deepcopy(history)
        projected = inject_memory_observation(history, "background")
        self.assertEqual(history, original)
        self.assertEqual(projected[0], original[0])
        self.assertEqual(projected[1]["content"], "background\n\nfirst")
        history.append({"role": "user", "content": "later"})
        self.assertEqual(inject_memory_observation(history, "background"), [*projected, history[-1]])
        self.assertEqual(inject_memory_observation(history, ""), history)

    def test_structured_messages_and_tool_pairs_stay_together(self):
        for history in ([], [{"role": "user", "content": [{"type": "tool_result", "content": "ok"}]}],
                        [{"role": "assistant", "tool_calls": [{"id": "x"}]},
                         {"role": "tool", "tool_call_id": "x", "content": "ok"}]):
            original = copy.deepcopy(history)
            with self.subTest(history=history):
                projected = inject_memory_observation(history, "background")
                self.assertEqual(projected, [{"role": "user", "content": "background"}, *original])
                self.assertEqual(history, original)


if __name__ == "__main__":
    unittest.main()
