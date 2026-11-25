#!/usr/bin/env python3
"""agy first-run prompt and name release on a failed start."""
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

LOADER = importlib.machinery.SourceFileLoader("hc_first_run", str(Path(__file__).with_name("herdr-cli")))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
MOD = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(MOD)

TRUST = ("Accessing workspace:\n\n/tmp/x\n\nDo you trust the contents of this project?\n\n"
         "Antigravity CLI requires permission to read, edit, and execute files here.\n\n"
         "> Yes, I trust this folder\n  No, exit\n")
PENDING = {"pane_id": "w0:p1", "name": "gem", "agent": "agy", "agent_status": "blocked", "launch_pending": True}
READY = {"pane_id": "w0:p1", "name": "gem", "agent": "agy", "agent_status": "idle", "interactive_ready": True}


class FirstRunKeysTest(unittest.TestCase):
    def test_exact_agy_prompt_gets_enter(self):
        self.assertEqual(MOD.first_run_keys("agy", TRUST), ["Enter"])

    def test_other_text_is_not_answered(self):
        self.assertIsNone(MOD.first_run_keys("agy", "Do you trust the contents of this project?\nOther choice"))
        self.assertIsNone(MOD.first_run_keys("agy", "Allow agy to delete files? [y/N]"))

    def test_grok_has_no_known_prompt(self):
        self.assertIsNone(MOD.first_run_keys("grok", TRUST))


class SettleTest(unittest.TestCase):
    def run_start(self, rows, screen, kind="agy"):
        sent = []
        calls = {"n": 0}

        def agent_row(_pane):
            row = rows[min(calls["n"], len(rows) - 1)]
            calls["n"] += 1
            return row

        def herdr(argv, timeout=None):
            if argv[:2] == ["agent", "start"]:
                raise MOD.HerdrError("agent gem is blocked during startup and is not ready for prompts", "BUSY")
            if argv[:2] == ["agent", "send-keys"]:
                sent.append(argv[3:])
            return {}

        with patch.object(MOD, "herdr", side_effect=herdr), patch.object(MOD, "agent_row", side_effect=agent_row), \
             patch.object(MOD, "agents", return_value=[]), patch.object(MOD, "screen_text", return_value=screen), \
             patch.object(MOD.time, "sleep", lambda s: None):
            try:
                result = MOD.start_on_pane("gem", kind, "w0:p1")
                return result, sent, None
            except MOD.HerdrError as error:
                return None, sent, error

    def test_trust_prompt_answered_then_ready(self):
        # rows seen: start check, loop (blocked), loop (ready)
        result, sent, error = self.run_start([PENDING, PENDING, READY], TRUST)
        self.assertIsNone(error)
        self.assertEqual(sent, [["Enter"]])
        self.assertTrue(result["first_run_handled"])

    def test_unknown_prompt_not_answered_and_name_released(self):
        # pending until the release loop sees the pane empty
        rows = [PENDING, PENDING, PENDING, None]
        result, sent, error = self.run_start(rows, "Allow agy to delete files? [y/N]")
        self.assertEqual(error.code, "START_BLOCKED")
        self.assertNotIn(["Enter"], sent)
        self.assertEqual(sent, [["C-c"]])
        self.assertIn("released", str(error))


class StaleNameTest(unittest.TestCase):
    def test_name_held_by_missing_pane_is_released(self):
        gone = {"pane_id": "w0:p9", "name": "gem", "agent": "agy"}
        calls = []
        with patch.object(MOD, "agents", return_value=[gone]), patch.object(MOD, "pane_exists", return_value=False), \
             patch.object(MOD, "herdr", side_effect=lambda argv, timeout=None: calls.append(argv) or {}):
            MOD.free_stale_name("gem", "w0:p1")
        self.assertEqual(calls[0][:3], ["pane", "release-agent", "w0:p9"])

    def test_name_held_by_live_other_pane_is_left(self):
        other = {"pane_id": "w0:p9", "name": "gem", "agent": "agy"}
        calls = []
        with patch.object(MOD, "agents", return_value=[other]), patch.object(MOD, "pane_exists", return_value=True), \
             patch.object(MOD, "herdr", side_effect=lambda argv, timeout=None: calls.append(argv) or {}):
            MOD.free_stale_name("gem", "w0:p1")
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
