#!/usr/bin/env python3
"""Tiers (card 6553): the picker, the filters, the tier table, and --kind grok. Run: python3 -m unittest
Nothing here starts a real agy, grok, codex or rpi session: herdr, start_on_pane and agent-usage-cli are faked.
Fake names only: this repo is public."""
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

LOADER = importlib.machinery.SourceFileLoader("herdrcli_tiers", str(Path(__file__).with_name("herdr-cli")))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
MOD = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(MOD)
REAL_DISABLED = dict(MOD.DISABLED_KINDS)
MOD.DISABLED_KINDS = {}  # most tests cover agy itself; DisabledKinds below checks the real off switch
REAL_DISABLED_PROVIDERS = dict(MOD.DISABLED_PROVIDERS)
MOD.DISABLED_PROVIDERS = {}  # most tests cover Codex rows; CodexPauseTest checks the real pause
REAL_FETCH_COOLDOWNS = MOD.fetch_cooldowns
MOD.fetch_cooldowns = lambda: ([], None)  # never call the real CLIProxy list; the cooldown tests patch it

ORDER = ["codex", "grok", "agy", "claude", "fireworks"]


def row(provider, model="m", kind="rpi"):
    return {"provider": provider, "model": model, "kind": kind}


def usage_json(claude=None, codex=None, grok=None, agy=None):
    """agent-usage-cli's `providers` object. Each argument is None (provider missing) or the numbers to show."""
    providers = {}
    if claude is not None:
        five, week = claude
        providers["claude"] = {"usage": {"windows": {"five_hour": {"utilization": 100 - five}, "seven_day": {"utilization": 100 - week}}}}
    if codex is not None:
        left, mins = codex if isinstance(codex, tuple) else (codex, 10080)
        providers["codex"] = {"usage": {"rateLimits": {"rateLimits": {
            "primary": {"usedPercent": 100 - left, "windowDurationMins": mins}, "secondary": None, "rateLimitReachedType": None}}}}
    if grok is not None:
        providers["grok"] = {"usage": {"usedPercent": 100 - grok, "remainingPercent": grok}}
    if agy is not None:
        five, week = agy
        providers["agy"] = {"usage": {"windows": {
            "gemini_five_hour": {"remainingPercent": five}, "gemini_seven_day": {"remainingPercent": week},
            "claude_and_gpt_five_hour": {"remainingPercent": 1}, "claude_and_gpt_seven_day": {"remainingPercent": 1}}}}
    return providers


def collector_claude(week, five=None):
    """Claude as agent-usage-cli gives it from the local collector (source collector): the account may have no 5-hour window."""
    def window(left):
        return {"utilization": 100 - left, "usedPercent": 100 - left, "remainingPercent": left, "resetsAt": "2026-11-30T07:00:00.000Z"}
    windows = {"seven_day": window(week)}
    if five is not None:
        windows["five_hour"] = window(five)
    return {"cli": {"command": "agent-usage collector", "version": "dashboard.json"}, "source": "collector",
            "account": {"email": "a@example.com", "accountsSeen": 4, "pick": "roomiest"}, "usage": {"windows": windows}}


def windows_for(table, providers):
    return {name: MOD.provider_windows(table["providers"][name], providers) for name in table["order"]}


class TierTableTest(unittest.TestCase):
    def test_shipped_table_has_every_provider_and_tier(self):
        table = MOD.load_tiers()
        self.assertEqual(table["order"], ORDER)
        self.assertEqual(table["prefer_first"], {"c": ["grok"]})
        pairs = {(r["provider"], r["tier"]) for r in table["rows"]}
        expected = {
            ("claude", "s"), ("claude", "a"), ("claude", "b"), ("claude", "c"),
            ("codex", "s"), ("codex", "a"), ("codex", "b"), ("codex", "c"),
            ("agy", "s"), ("agy", "a"), ("agy", "b"), ("agy", "c"),
            ("grok", "c"),
            ("fireworks", "b"), ("fireworks", "c"),
        }
        self.assertEqual(pairs, expected)
        self.assertFalse(any("build-fast" in r["model"] for r in table["rows"]))

    def test_kinds_client_ok_and_secret_guard_follow_the_rules(self):
        for r in MOD.load_tiers()["rows"]:
            self.assertEqual(r["client_ok"], r["provider"] in ("claude", "codex", "fireworks"), r)
            self.assertEqual(r["secret_guard"], r["kind"] in ("pi", "rpi"), r)
            self.assertEqual(r["kind"], {"agy": "agy", "grok": "grok"}.get(r["provider"], "rpi"), r)

    def test_rpi_rows_use_a_provider_slash_id_model(self):
        for r in MOD.load_tiers()["rows"]:
            if r["kind"] == "rpi":
                self.assertRegex(r["model"], r"^cliproxy(-codex|-fireworks)?/[\w.\-]+$")

    def test_every_row_has_a_comment_line_above_it(self):
        lines = Path(MOD.tiers_path()).read_text().splitlines()
        for i, line in enumerate(lines):
            if line.strip() == "[[row]]":
                self.assertTrue(lines[i - 1].startswith("# "), f"row at line {i + 1} has no comment")

    def write_table(self, text):
        path = Path(tempfile.mkdtemp()) / "tiers.toml"
        self.addCleanup(lambda: shutil.rmtree(path.parent, ignore_errors=True))
        path.write_text(text)
        return str(path)

    HEAD = ('[settings]\norder = ["agy", "claude"]\n[providers.agy]\nusage = "agy"\n[providers.claude]\nusage = "claude"\n')

    def test_secret_guard_on_a_kind_without_one_is_refused(self):
        path = self.write_table(self.HEAD + '[[row]]\nprovider="agy"\ntier="smart"\nmodel="x"\nkind="agy"\nclient_ok=false\nsecret_guard=true\n')
        with self.assertRaises(MOD.HerdrError) as caught:
            MOD.load_tiers(path)
        self.assertEqual(caught.exception.code, "TIER_CONFIG")
        self.assertIn("no secret guard", str(caught.exception))

    def test_missing_field_unknown_tier_and_duplicate_are_refused(self):
        good = 'provider="agy"\ntier="smart"\nmodel="x"\nkind="agy"\nclient_ok=false\nsecret_guard=false\n'
        for body in ('provider="agy"\ntier="smart"\n', good.replace('"smart"', '"genius"'), good + "[[row]]\n" + good):
            with self.assertRaises(MOD.HerdrError):
                MOD.load_tiers(self.write_table(self.HEAD + "[[row]]\n" + body))

    def test_missing_file_is_refused(self):
        with self.assertRaises(MOD.HerdrError) as caught:
            MOD.load_tiers("/nonexistent/tiers.toml")
        self.assertEqual(caught.exception.code, "TIER_CONFIG")

    def test_table_comes_from_the_env_or_next_to_the_script(self):
        with patch.dict(MOD.os.environ, {MOD.TIERS_ENV: "/x/y.toml"}):
            self.assertEqual(MOD.tiers_path(), "/x/y.toml")
        with patch.dict(MOD.os.environ, {}, clear=True):
            self.assertEqual(MOD.tiers_path(), str(Path(__file__).with_name("tiers.toml").resolve()))


class UsageReadTest(unittest.TestCase):
    def setUp(self):
        self.table = MOD.load_tiers()

    def test_each_provider_reads_its_own_windows(self):
        got = windows_for(self.table, usage_json(claude=(67, 53), codex=92, grok=100, agy=(93, 98)))
        self.assertEqual(got["claude"], [("5h", 67.0), ("week", 53.0)])
        self.assertEqual(got["codex"], [("week", 92.0)])
        self.assertEqual(got["grok"], [("week", 100.0)])
        self.assertEqual(got["agy"], [("5h", 93.0), ("week", 98.0)])  # Gemini windows, not claude_and_gpt
        self.assertIsNone(got["fireworks"])

    def test_claude_from_the_collector_reads_the_same_windows(self):
        both = windows_for(self.table, {"claude": collector_claude(53, five=67)})
        self.assertEqual(both["claude"], [("5h", 67.0), ("week", 53.0)])
        week_only = windows_for(self.table, {"claude": collector_claude(76)})
        self.assertEqual(week_only["claude"], [("week", 76.0)])
        self.assertEqual(windows_for(self.table, {"claude": collector_claude(0)})["claude"], [("week", 0.0)])

    def test_claude_collector_result_without_windows_is_no_number(self):
        result = collector_claude(50)
        result["usage"]["windows"] = {}
        self.assertIsNone(windows_for(self.table, {"claude": result})["claude"])

    def test_codex_names_a_five_hour_window_by_its_length(self):
        got = windows_for(self.table, usage_json(codex=(40, 300)))
        self.assertEqual(got["codex"], [("5h", 40.0)])

    def test_codex_limit_reached_counts_as_zero_left(self):
        providers = usage_json(codex=50)
        providers["codex"]["usage"]["rateLimits"]["rateLimits"]["rateLimitReachedType"] = "primary"
        self.assertEqual(min(p for _, p in windows_for(self.table, providers)["codex"]), 0.0)

    def test_missing_provider_or_empty_usage_is_no_number(self):
        got = windows_for(self.table, {"codex": {"usage": {}}, "grok": {}})
        self.assertTrue(all(v is None for v in got.values()))

    def test_fetch_usage_reads_the_json_and_the_errors(self):
        out = json.dumps({"ok": True, "data": {"providers": {"grok": {"usage": {}}},
                                               "errors": [{"provider": "claude", "code": "CLI_FAILED", "message": "Claude CLI command failed"}]}})
        done = subprocess.CompletedProcess([], 0, stdout=out, stderr="")
        with patch.object(MOD.subprocess, "run", return_value=done):
            providers, errors, note = MOD.fetch_usage()
        self.assertEqual((list(providers), errors, note), (["grok"], {"claude": "Claude CLI command failed"}, None))

    def test_fetch_usage_failure_is_a_note_not_a_crash(self):
        with patch.object(MOD.subprocess, "run", side_effect=FileNotFoundError("agent-usage-cli")):
            providers, errors, note = MOD.fetch_usage()
        self.assertEqual((providers, errors), ({}, {}))
        self.assertIn("agent-usage-cli gave no data", note)
        with patch.object(MOD.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="not json", stderr="")):
            self.assertIn("no data", MOD.fetch_usage()[2])


class PickerTest(unittest.TestCase):
    def setUp(self):
        self.table = MOD.load_tiers()

    def rank(self, providers, names=ORDER):
        rows = [row(n) for n in names]
        return MOD.rank_providers(rows, windows_for(self.table, providers), ORDER, 5)

    def names(self, entries):
        return [e["provider"] for e in entries]

    def test_most_quota_left_wins(self):
        entries = self.rank(usage_json(claude=(80, 80), codex=92, grok=60, agy=(93, 98)))
        # 93 beats codex 92, claude 80, grok 60; fireworks has no number, so it comes last
        self.assertEqual(self.names(entries), ["agy", "codex", "claude", "grok", "fireworks"])

    def test_tightest_window_is_the_number(self):
        # agy week is 98 but its 5-hour window is 40: it counts 40 and loses to codex 70
        entries = self.rank(usage_json(codex=70, agy=(40, 98)), ["codex", "agy"])
        self.assertEqual(self.names(entries), ["codex", "agy"])
        self.assertEqual(entries[1]["left"], 40.0)

    def test_tie_goes_by_the_fixed_order(self):
        entries = self.rank(usage_json(claude=(70, 70), codex=70, grok=70, agy=(70, 70)))
        self.assertEqual(self.names(entries), ["codex", "grok", "agy", "claude", "fireworks"])
        # the same tie with the rows given in another order: same result
        shuffled = self.rank(usage_json(claude=(70, 70), codex=70, grok=70, agy=(70, 70)), ["fireworks", "agy", "claude", "grok", "codex"])
        self.assertEqual(self.names(shuffled), ["codex", "grok", "agy", "claude", "fireworks"])

    def test_claude_with_a_collector_number_keeps_its_place_in_a_tie(self):
        providers = usage_json(codex=70, grok=70, agy=(70, 70))
        providers["claude"] = collector_claude(70)
        self.assertEqual(self.names(self.rank(providers)), ["codex", "grok", "agy", "claude", "fireworks"])
        self.assertEqual([e["group"] for e in self.rank(providers)], [0, 0, 0, 0, 1])

    def test_claude_with_a_collector_number_wins_or_loses_on_the_number(self):
        providers = usage_json(codex=70, grok=60, agy=(65, 65))
        providers["claude"] = collector_claude(76)
        self.assertEqual(self.names(self.rank(providers)), ["claude", "codex", "agy", "grok", "fireworks"])
        providers["claude"] = collector_claude(0)  # used up: behind fireworks, which has no number
        self.assertEqual(self.names(self.rank(providers)), ["codex", "agy", "grok", "fireworks", "claude"])

    def test_no_usage_data_sits_after_providers_with_a_number(self):
        entries = self.rank(usage_json(codex=30))  # claude, grok, agy, fireworks have no number
        self.assertEqual(self.names(entries), ["codex", "grok", "agy", "claude", "fireworks"])
        self.assertEqual([e["group"] for e in entries], [0, 1, 1, 1, 1])

    def test_fireworks_has_a_fixed_place_after_claude_without_data(self):
        entries = self.rank({}, ["fireworks", "claude"])
        self.assertEqual(self.names(entries), ["claude", "fireworks"])

    def test_everything_without_data_uses_the_fixed_order(self):
        self.assertEqual(self.names(self.rank({})), ORDER)

    def test_a_provider_below_the_floor_goes_behind_ones_without_data(self):
        entries = self.rank(usage_json(codex=3, grok=2))
        self.assertEqual(self.names(entries), ["agy", "claude", "fireworks", "codex", "grok"])
        self.assertEqual([e["group"] for e in entries], [1, 1, 1, 2, 2])  # below the floor: codex 3 before grok 2

    def test_exactly_the_floor_still_counts(self):
        self.assertEqual(self.rank(usage_json(codex=5), ["codex", "fireworks"])[0]["group"], 0)

    def test_the_why_names_the_numbers_compared(self):
        providers = usage_json(codex=92, grok=100, agy=(93, 98))
        entries = self.rank(providers)
        why = MOD.explain_pick("mid", entries, 5, {"claude": "Claude CLI command failed"})
        self.assertIn("mid: grok m", why)
        self.assertIn("100% vs 93% for agy", why)
        self.assertIn("grok 100% left (week 100%)", why)
        self.assertIn("agy 93% left (5h 93%, week 98%)", why)
        self.assertIn("claude no usage data (Claude CLI command failed)", why)
        self.assertIn("fireworks no usage data", why)

    def test_the_why_names_the_floor_when_it_skips_a_provider(self):
        # Nov 28 (pc_6d93e3e0): codex had 3% left, claude 99%; the why said only "below the floor"
        table = MOD.load_tiers()
        rows = [row("codex"), row("claude"), row("fireworks")]
        entries = MOD.rank_providers(rows, windows_for(table, usage_json(claude=(99, 99), codex=3)), ORDER, 5)
        self.assertEqual([e["provider"] for e in entries], ["claude", "fireworks", "codex"])
        why = MOD.explain_pick("b", entries, 5)
        self.assertIn("codex 3% left (week 3%): below the 5% floor, used only after every other provider", why)
        self.assertIn("the only allowed provider at or above the 5% floor", why)

    def test_the_why_says_tie_and_no_data_reasons(self):
        tie = MOD.explain_pick("smart", self.rank(usage_json(codex=70, grok=70), ["codex", "grok"]), 5)
        self.assertIn("tied at 70% left with grok; the fixed order puts codex first", tie)
        nodata = MOD.explain_pick("dumb", self.rank({}, ["claude", "fireworks"]), 5)
        self.assertIn("no allowed provider has a usage number", nodata)


class TierWorld(unittest.TestCase):
    """A fake herdr with a client manager, Misc, HQ roles and a managers file. Used by the filter and grok tests."""

    SPACES = [{"workspace_id": "wM", "label": "misc"}, {"workspace_id": "wA", "label": "acme"},
              {"workspace_id": "wH", "label": "hq"}, {"workspace_id": "wT", "label": "tools"}]
    TABS = {
        "wM": [("wM:t1", "Misc manager"), ("wM:t2", "some lane")],
        "wA": [("wA:t1", "Acme manager"), ("wA:t2", "acme lane")],
        "wH": [("wH:t1", "\u2b50 Overseer"), ("wH:t2", "Gmail"), ("wH:t3", "Poller")],
        "wT": [("wT:t1", "tools lane"), ("wT:t2", "tools manager")],
    }

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.projects = self.tmp / "projects"
        for name in ("acme", "acme-api", "misc", "hq"):
            (self.projects / name / "app").mkdir(parents=True)
        (self.tmp / "tools" / "herdr-cli").mkdir(parents=True)
        self.managers = self.tmp / "managers.yml"
        self.managers.write_text(
            "hq:\n  workspace: hq\n  roles:\n"
            "    overseer: { tab: overseer }\n    gmail: { tab: gmail }\n"
            "managers:\n"
            f"  admin:\n    agent: misc\n    workspace: misc\n    cwd: {self.projects}/misc\n"
            f"  acme:\n    client: true\n    workspace: acme\n    cwd: {self.projects}/acme\n    repos: [acme-api]\n"
        )
        self.env = {"HOME": str(self.tmp), "HERDR_CLI_MANAGERS": str(self.managers), "HERDR_CLI_PROJECTS": str(self.projects)}
        self.calls = []

    def fake_herdr(self, args, timeout=None):
        self.calls.append(list(args))
        if args[:2] == ["workspace", "list"]:
            return {"workspaces": self.SPACES}
        if args[:2] == ["tab", "get"]:
            for ws, tabs in self.TABS.items():
                for tab_id, label in tabs:
                    if tab_id == args[2]:
                        return {"tab": {"tab_id": tab_id, "workspace_id": ws, "label": label}}
            return {"tab": {}}
        if args[:2] == ["tab", "list"]:
            return {"tabs": [{"tab_id": t, "label": l} for t, l in self.TABS[args[3]]]}
        if args[:2] == ["agent", "list"]:
            return {"agents": list(getattr(self, "agents", []))}
        if args[:2] == ["pane", "list"]:
            return {"panes": [{"tab_id": "wX:t1", "pane_id": "p1", "cwd": str(getattr(self, "cwd", self.tmp))}]}
        if args[:2] == ["pane", "process-info"]:
            return {"process_info": self.process_info()}
        if args[:2] == ["tab", "create"]:
            return {"tab": {"tab_id": "wX:t1", "label": "x"}, "root_pane": {"pane_id": "p1"}}
        return {}

    SHELL = 100

    def process_info(self):
        """Fake `herdr pane process-info`: the shell, plus the foreground programs left in self.fg (none: at the prompt)."""
        if getattr(self, "process_info_broken", False):
            raise MOD.HerdrError("unknown command", "HERDR")
        fg = list(getattr(self, "fg", []))
        return {"pane_id": "p1", "shell_pid": self.SHELL,
                "foreground_process_group_id": fg[-1]["pid"] if fg else self.SHELL,
                "foreground_processes": fg or [{"pid": self.SHELL, "name": "zsh"}]}

    def fake_signal(self, pid, sig):
        """Fake kill by exact PID. A process in self.fg exits on SIGTERM unless self.ignores_term; when the last agent
        process exits, herdr drops the agent row (unless self.row_lingers)."""
        self.events.append(("signal", pid, sig))
        if getattr(self, "ignores_term", False):
            return
        self.fg = [p for p in getattr(self, "fg", []) if p["pid"] != pid]
        if not self.fg and not getattr(self, "row_lingers", False):
            self.agents = [a for a in getattr(self, "agents", []) if a.get("pane_id") != "p1"]

    def run_cmd(self, fn, argv, cwd, usage=None, env=None, started=None):
        """Run a command against the fake world. `started` collects (name, kind, extra) of every start_on_pane."""
        self.cwd = cwd
        started = [] if started is None else started
        self.events = getattr(self, "events", [])

        def fake_start(name, kind, pane_id, **kw):
            self.events.append(("start", name))
            started.append((name, kind, kw.get("extra")))
        providers = usage_json(codex=92, grok=100, agy=(93, 98)) if usage is None else usage
        pane = {"pane_id": "p1", "cwd": str(cwd) if cwd else None}
        self.stderr = io.StringIO()
        with patch.dict(MOD.os.environ, self.env if env is None else env, clear=True), \
             patch.object(MOD.sys, "stderr", self.stderr), \
             patch.object(MOD, "herdr", side_effect=self.fake_herdr), \
             patch.object(MOD, "pane_for_tab", return_value=pane), \
             patch.object(MOD, "fetch_usage", return_value=(providers, {"claude": "Claude CLI command failed"}, None)), \
             patch.object(MOD, "start_on_pane", side_effect=fake_start), \
             patch.object(MOD, "signal_pid", side_effect=self.fake_signal), \
             patch.object(MOD, "ancestor_pids", side_effect=lambda: list(getattr(self, "ancestors", [1, 2]))), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            return fn(argv)

    def start(self, argv, tab, cwd=None, **kw):
        return self.run_cmd(MOD.cmd_start, argv[:1] + ["--tab", tab] + argv[1:], cwd or self.tools, **kw)

    @property
    def tools(self):
        return self.tmp / "tools" / "herdr-cli"

    def refused(self, fn, *args, code=None, **kw):
        with self.assertRaises(MOD.HerdrError) as caught:
            fn(*args, **kw)
        if code:
            self.assertEqual(caught.exception.code, code)
        return str(caught.exception)


class TierStartTest(TierWorld):
    def test_tier_picks_the_provider_with_most_quota_and_starts_it(self):
        # default usage: grok 100, agy 93/98, codex 92; grok is C-only, so B/mid picks agy Hydrogen XHigh
        started = []
        out = self.start(["lane", "--tier", "mid"], "wT:t1", started=started)
        self.assertEqual(started, [("lane", "agy", ["--model", "gemini-4-hydrogen-xhigh"])])
        self.assertEqual((out["kind"], out["provider"], out["model"], out["tier"]), ("agy", "agy", "gemini-4-hydrogen-xhigh", "b"))
        self.assertIn("agy 93% left", out["why"])
        self.assertIn("codex 92% left", out["why"])
        self.assertEqual([c["provider"] for c in out["compared"]][:2], ["agy", "codex"])

    def test_each_tier_uses_its_own_model_row_and_aliases(self):
        # default usage: grok 100, agy 93/98, codex 92; s/a/b go to agy, c/dumb drains grok first
        cases = (
            ("s", "agy", ["--model", "gemini-4-neon-xhigh"]),
            ("a", "agy", ["--model", "gemini-4-neon-high"]),
            ("smart", "agy", ["--model", "gemini-4-neon-high"]),
            ("b", "agy", ["--model", "gemini-4-hydrogen-xhigh"]),
            ("mid", "agy", ["--model", "gemini-4-hydrogen-xhigh"]),
            ("c", "grok", ["--model", "grok-4.7", "--reasoning-effort", "high"]),
            ("dumb", "grok", ["--model", "grok-4.7", "--reasoning-effort", "high"]),
        )
        for tier, kind, extra in cases:
            started = []
            self.start(["lane", "--tier", tier], "wT:t1", started=started)
            self.assertEqual(started[0][1:], (kind, extra), tier)

    def test_c_tier_drains_grok_first_even_when_claude_and_agy_have_more_quota(self):
        started = []
        usage = usage_json(codex=90, grok=25, agy=(95, 95))
        usage["claude"] = collector_claude(95)
        out = self.start(["lane", "--tier", "c"], "wT:t1", usage=usage, started=started)
        self.assertEqual((out["provider"], out["model"], out["effort"]), ("grok", "grok-4.7", "high"))
        self.assertEqual(started, [("lane", "grok", ["--model", "grok-4.7", "--reasoning-effort", "high"])])
        self.assertIn("preferred specialist", out["why"])

    def test_c_tier_falls_off_grok_when_grok_is_below_floor(self):
        started = []
        usage = usage_json(codex=50, grok=3, agy=(80, 80))
        usage["claude"] = collector_claude(70)
        out = self.start(["lane", "--tier", "c"], "wT:t1", usage=usage, started=started)
        self.assertEqual((out["provider"], out["model"]), ("agy", "gemini-3.8-flash-high"))

    def test_rpi_pick_passes_the_provider_slash_model_and_thinking_effort(self):
        started = []
        usage = usage_json(codex=95, grok=10, agy=(20, 20))
        out = self.start(["lane", "--tier", "a"], "wT:t1", usage=usage, started=started)
        self.assertEqual(started, [("lane", "rpi", ["--model", "cliproxy-codex/gpt-6.2-astra", "--thinking", "high"])])
        self.assertEqual((out["kind"], out["effort"]), ("rpi", "high"))

    def test_start_tier_sees_claudes_collector_number_and_passes_effort(self):
        started = []
        usage = usage_json(codex=70, grok=100, agy=(65, 65))
        usage["claude"] = collector_claude(76)
        out = self.start(["lane", "--tier", "b"], "wT:t1", usage=usage, started=started)
        self.assertEqual(started, [("lane", "rpi", ["--model", "cliproxy/claude-sonnet-5-6", "--thinking", "xhigh"])])
        self.assertIn("claude 76% left (week 76%)", out["why"])
        self.assertNotIn("claude no usage data", out["why"])

    def test_agy_pick_runs_agy_with_its_model(self):
        started = []
        usage = usage_json(codex=20, grok=100, agy=(99, 99))
        self.start(["lane", "--tier", "a"], "wT:t1", usage=usage, started=started)
        self.assertEqual(started, [("lane", "agy", ["--model", "gemini-4-neon-high"])])

    def test_disabled_agy_is_never_picked_even_with_the_most_quota(self):
        """Christian, Nov 29: agy is off. With the real switch on, --tier a never starts agy, even with the most quota."""
        self.assertIn("agy", REAL_DISABLED)
        started = []
        usage = usage_json(codex=20, grok=100, agy=(99, 99))
        with patch.object(MOD, "DISABLED_KINDS", REAL_DISABLED):
            self.start(["lane", "--tier", "a"], "wT:t1", usage=usage, started=started)
        self.assertTrue(started)
        self.assertNotEqual(started[0][1], "agy")

    def test_codex_pause_is_never_picked_even_with_the_most_quota(self):
        """Christian, Dec 14: Codex is paused. With the real switch on, no tier picks a codex row, even with the most quota."""
        self.assertIn("codex", REAL_DISABLED_PROVIDERS)
        for tier in ("s", "a", "b", "c"):
            started = []
            usage = usage_json(claude=(30, 30), codex=99, grok=10, agy=(10, 10))
            with patch.object(MOD, "DISABLED_PROVIDERS", REAL_DISABLED_PROVIDERS):
                self.start(["lane", "--tier", tier], "wT:t1", usage=usage, started=started)
            self.assertTrue(started, tier)
            self.assertNotIn("codex", " ".join(started[0][2]), tier)

    def test_codex_pause_refuses_an_explicit_codex_model(self):
        with patch.object(MOD, "DISABLED_PROVIDERS", REAL_DISABLED_PROVIDERS):
            for model in ("cliproxy-codex/gpt-6.2-sol", "openai-codex/gpt-6-sol"):
                with self.assertRaises(MOD.HerdrError) as caught:
                    MOD.split_extra(["lane", "--model", model])
                self.assertEqual(caught.exception.code, "PROVIDER_DISABLED")
            self.assertEqual(MOD.split_extra(["lane", "--model", "cliproxy/claude-sonnet-5-5"])[1],
                             ["--model", "cliproxy/claude-sonnet-5-5"])

    def test_disabled_agy_explicit_kind_is_refused_and_nothing_starts(self):
        with patch.object(MOD, "DISABLED_KINDS", REAL_DISABLED):
            with self.assertRaises(MOD.HerdrError) as caught:
                MOD.refuse_no_guard_kind("agy", "lane", "wT:t1", False)
        self.assertEqual(caught.exception.code, "KIND_DISABLED")
        self.assertIn("turned off", str(caught.exception))

    def test_passthrough_flags_after_dashdash_are_kept_and_override_effort(self):
        started = []
        self.start(["lane", "--tier", "c", "--", "--effort", "low"], "wT:t1", started=started)
        self.assertEqual(started[0][2], ["--model", "grok-4.7", "--effort", "low"])
        started = []
        usage = usage_json(codex=95, agy=(10, 10))
        self.start(["lane", "--tier", "a", "--", "--thinking", "max"], "wT:t1", usage=usage, started=started)
        self.assertEqual(started[0][2], ["--model", "cliproxy-codex/gpt-6.2-astra", "--thinking", "max"])

    def test_missing_usage_data_everywhere_uses_the_fixed_order(self):
        started = []
        out = self.start(["lane", "--tier", "smart"], "wT:t1", usage={}, started=started)
        self.assertEqual(out["provider"], "codex")
        self.assertIn("no usage data", out["why"])

    def test_tier_with_model_or_kind_is_refused_and_nothing_starts(self):
        for extra in (["--model", "x/y"], ["--kind", "pi"], ["--kind", "agy", "--model", "m"]):
            started = []
            message = self.refused(self.start, ["lane", "--tier", "smart", *extra], "wT:t1", started=started, code="USAGE")
            self.assertIn("one way to choose", message)
            self.assertEqual(started, [])
        self.assertFalse([c for c in self.calls if c[0] == "agent" and c[1] == "start"])

    def test_unknown_tier_is_refused(self):
        self.refused(self.start, ["lane", "--tier", "genius"], "wT:t1", code="USAGE")

    def test_start_without_tier_is_unchanged(self):
        started = []
        out = self.start(["lane", "--kind", "pi", "--model", "a/b"], "wT:t1", started=started)
        self.assertEqual(started, [("lane", "pi", ["--model", "a/b"])])
        self.assertEqual(out, {"tab_id": "wT:t1", "name": "lane", "kind": "pi"})


class TierFilterTest(TierWorld):
    def test_client_project_keeps_only_client_ok_providers(self):
        for tier in MOD.TIERS:
            started = []
            out = self.start(["lane", "--tier", tier], "wA:t2", cwd=self.projects / "acme" / "app", started=started)
            self.assertIn(out["provider"], ("claude", "codex", "fireworks"))
            self.assertEqual(out["kind"], "rpi")
            self.assertTrue(all(c["provider"] in ("claude", "codex", "fireworks") for c in out["compared"]))
            self.assertIn("client project", out["filters"][0])

    def test_client_repo_folder_counts_too(self):
        out = self.start(["lane", "--tier", "mid"], "wA:t2", cwd=self.projects / "acme-api")
        self.assertEqual(out["provider"], "codex")  # grok and agy have more quota, but they are not client_ok

    def test_git_worktree_of_a_client_repo_counts_too(self):
        # worktree central (Nov 24): client worktrees now live in ~/worktrees/REPO/NAME, outside the client folder
        repo = self.projects / "acme"
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "x")
        wt = self.tmp / "worktrees" / "acme" / "lane"
        git("worktree", "add", "-q", str(wt))
        out = self.start(["lane", "--tier", "mid"], "wT:t1", cwd=wt)
        self.assertIn(out["provider"], ("claude", "codex", "fireworks"))
        self.assertIn("git worktree of client project", out["filters"][0])
        for kind in ("agy", "grok"):
            msg = self.refused(self.start, ["lane", "--kind", kind], "wT:t1", cwd=wt)
            self.assertIn("git worktree of client project", msg)

    def test_outside_a_client_project_all_providers_stay(self):
        out = self.start(["lane", "--tier", "c"], "wT:t1")
        self.assertEqual(out["filters"], [])
        self.assertEqual(len(out["compared"]), 5)

    def test_unreadable_managers_file_fails_closed_to_client_ok_and_rpi_only(self):
        env = dict(self.env, HERDR_CLI_MANAGERS=str(self.tmp / "gone.yml"))
        out = self.start(["lane", "--tier", "mid"], "wT:t1", env=env)
        self.assertEqual(out["kind"], "rpi")
        self.assertEqual(len(out["filters"]), 2)

    def test_unknown_folder_counts_as_a_client_project(self):
        started = []
        self.cwd = None
        with patch.dict(MOD.os.environ, self.env, clear=True), \
             patch.object(MOD, "herdr", side_effect=self.fake_herdr), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "p1", "cwd": None}), \
             patch.object(MOD, "fetch_usage", return_value=(usage_json(grok=100), {}, None)), \
             patch.object(MOD, "start_on_pane", side_effect=lambda *a, **kw: started.append(a[1])), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            MOD.cmd_start(["lane", "--tab", "wT:t1", "--tier", "mid"])
        self.assertEqual(started, ["rpi"])

    def test_client_workspace_counts_even_outside_a_client_folder(self):
        # TriGate, Nov 24: --tier dumb in the client workspace picked grok because the folder was not a client folder
        out = self.start(["lane", "--tier", "dumb"], "wA:t2", cwd=self.tools)
        self.assertIn(out["provider"], ("claude", "codex", "fireworks"))
        self.assertIn("client workspace acme", out["filters"][0])

    def test_caller_in_a_client_workspace_counts_too(self):
        env = dict(self.env, HERDR_WORKSPACE_ID="wA", HERDR_TAB_ID="wA:t1")
        out = self.start(["lane", "--tier", "mid"], "wT:t1", env=env)
        self.assertIn(out["provider"], ("claude", "codex", "fireworks"))
        self.assertIn("the caller is in client workspace acme", out["filters"][0])

    def test_non_client_caller_and_tab_keep_all_providers(self):
        env = dict(self.env, HERDR_WORKSPACE_ID="wM", HERDR_TAB_ID="wM:t2")
        out = self.start(["lane", "--tier", "mid"], "wT:t1", env=env)
        self.assertEqual(out["filters"], [])

    # ---- usage cooldowns (Tasks 88cb39cc): never start a lane on a model whose credentials are all cooling down ----
    def with_cooldowns(self, accounts, argv, **kw):
        env = dict(self.env, HERDR_WORKSPACE_ID="wM", HERDR_TAB_ID="wM:t2")
        with patch.object(MOD, "fetch_cooldowns", return_value=(accounts, None)):
            return self.start(argv, "wT:t1", env=env, **kw)

    @staticmethod
    def cool(provider, *models, until="2026-12-03T20:00:00Z"):
        return {"provider": provider, "disabled": False,
                "cooldowns": [{"model": m, "reason": "quota", "httpStatus": 429, "retryAt": until} for m in models]}

    def test_cooled_down_codex_model_is_skipped(self):
        out = self.with_cooldowns([self.cool("codex", "gpt_6_2_sol")], ["lane", "--tier", "b"])
        self.assertNotEqual(out["provider"], "codex")
        self.assertIn("usage cooldown: codex cliproxy-codex/gpt-6.2-sol until 2026-12-03T20:00:00Z", out["filters"])
        self.assertIn("--tier skips codex", self.stderr.getvalue())

    def test_cooldown_on_another_model_or_one_free_credential_keeps_the_provider(self):
        base = self.with_cooldowns([], ["lane", "--tier", "b"])["provider"]
        out = self.with_cooldowns([self.cool("codex", "gpt_6_2_astra")], ["lane", "--tier", "b"])
        self.assertEqual((out["provider"], out["filters"]), (base, []))
        free = {"provider": "codex", "disabled": False, "cooldowns": []}
        out = self.with_cooldowns([self.cool("codex", "gpt_6_2_sol"), free], ["lane", "--tier", "b"])
        self.assertEqual((out["provider"], out["filters"]), (base, []))

    def test_every_credential_cooling_or_disabled_skips_and_names_the_latest_retry(self):
        off = {"provider": "codex", "disabled": True, "cooldowns": []}
        accounts = [self.cool("codex", "gpt_6_2_sol", until="2026-12-03T18:00:00Z"),
                    self.cool("codex", "gpt_6_2_sol", until="2026-12-03T21:00:00Z"), off]
        out = self.with_cooldowns(accounts, ["lane", "--tier", "b"])
        self.assertIn("until 2026-12-03T21:00:00Z", " ".join(out["filters"]))

    def test_every_allowed_provider_cooling_is_refused_with_tier_cooldown(self):
        accounts = [self.cool("codex", "gpt_6_2_sol"), self.cool("claude", "claude_sonnet_5_6")]
        # fireworks and agy have no credential list, so a secret lane (rpi only) keeps fireworks: not refused
        out = self.with_cooldowns(accounts, ["lane", "--tier", "b", "--secrets"])
        self.assertEqual(out["provider"], "fireworks")
        # no provider left at all: the table with only the two cooled rows
        table = MOD.load_tiers()
        table["rows"] = [r for r in table["rows"] if r["provider"] in ("codex", "claude")]
        with patch.object(MOD, "load_tiers", return_value=table):
            self.refused(self.with_cooldowns, accounts, ["lane", "--tier", "b"], code="TIER_COOLDOWN")

    def test_cooldown_list_failure_skips_nothing_and_adds_a_note(self):
        env = dict(self.env, HERDR_WORKSPACE_ID="wM", HERDR_TAB_ID="wM:t2")
        with patch.object(MOD, "fetch_cooldowns", return_value=([], "cooldown list unavailable (X)")):
            out = self.start(["lane", "--tier", "b"], "wT:t1", env=env)
        self.assertEqual(out["filters"], [])
        self.assertIn("cooldown list unavailable", out["why"])

    def test_fetch_cooldowns_reads_the_script_json(self):
        script = self.tmp / "fake-cooldowns"
        script.write_text("#!/bin/sh\necho '{\"ok\":true,\"data\":{\"accounts\":[{\"provider\":\"codex\",\"cooldowns\":[]}]}}'\n")
        script.chmod(0o755)
        with patch.dict(MOD.os.environ, {MOD.COOLDOWNS_ENV: str(script)}):
            accounts, note = REAL_FETCH_COOLDOWNS()
        self.assertEqual((accounts, note), ([{"provider": "codex", "cooldowns": []}], None))
        script.write_text("#!/bin/sh\necho '{\"ok\":false,\"error\":{\"code\":\"CLIPROXY_KEY_MISSING\"}}'\nexit 1\n")
        with patch.dict(MOD.os.environ, {MOD.COOLDOWNS_ENV: str(script)}):
            accounts, note = REAL_FETCH_COOLDOWNS()
        self.assertEqual(accounts, [])
        self.assertIn("CLIPROXY_KEY_MISSING", note)

    def test_model_key_matches_the_script_spelling(self):
        self.assertEqual(MOD.model_key("cliproxy-codex/gpt-6.2-sol"), "gpt_6_2_sol")
        self.assertEqual(MOD.model_key("cliproxy/claude-opus-5-5"), "claude_opus_5_5")

    def test_agy_start_in_a_client_workspace_refused_even_outside_a_client_folder(self):
        msg = self.refused(self.start, ["lane", "--kind", "agy"], "wA:t2", cwd=self.tools, code="AGY_BLOCK")
        self.assertIn("client workspace acme", msg)

    def test_grok_start_from_a_client_workspace_caller_refused(self):
        env = dict(self.env, HERDR_WORKSPACE_ID="wA", HERDR_TAB_ID="wA:t1")
        msg = self.refused(self.start, ["lane", "--kind", "grok"], "wT:t1", env=env)
        self.assertIn("client workspace acme", msg)

    def test_secrets_flag_keeps_only_rpi_providers(self):
        for tier in MOD.TIERS:
            out = self.start(["lane", "--tier", tier, "--secrets"], "wT:t1")
            self.assertEqual(out["kind"], "rpi")
            self.assertTrue(all(c["provider"] in ("claude", "codex", "fireworks") for c in out["compared"]))
            self.assertIn("--secrets", out["filters"][0])

    def test_manager_tab_is_a_secret_lane(self):
        out = self.start(["misc", "--tier", "mid"], "wM:t1")  # name is a manager agent, and it is the leftmost tab
        self.assertEqual(out["kind"], "rpi")
        self.assertIn("secret lane", out["filters"][0])

    def test_leftmost_tab_of_a_manager_workspace_is_a_secret_lane_whatever_its_name(self):
        out = self.start(["anything", "--tier", "mid"], "wM:t1")
        self.assertEqual(out["kind"], "rpi")
        self.assertIn("leftmost", out["filters"][0])

    def test_a_lane_in_a_manager_workspace_is_not(self):
        out = self.start(["anything", "--tier", "c"], "wM:t2")
        self.assertEqual(out["filters"], [])
        self.assertEqual(out["provider"], "grok")

    def test_every_tab_in_the_hq_workspace_is_a_secret_lane(self):
        for tab in ("wH:t1", "wH:t2", "wH:t3"):
            out = self.start(["role", "--tier", "dumb"], tab)
            self.assertEqual(out["kind"], "rpi", tab)

    def test_hq_role_names_are_secret_lanes_anywhere(self):
        for name in ("overseer", "gmail", "poller", "security", "intake"):  # managers file roles, and the table's own names
            self.assertEqual(self.start([name, "--tier", "mid"], "wT:t1")["kind"], "rpi", name)

    def test_label_that_says_manager_is_a_secret_lane(self):
        self.assertEqual(self.start(["x", "--tier", "mid"], "wT:t2")["kind"], "rpi")

    def test_client_and_secret_together_leave_claude_codex_fireworks(self):
        out = self.start(["lane", "--tier", "smart", "--secrets"], "wA:t2", cwd=self.projects / "acme")
        self.assertEqual(len(out["filters"]), 2)
        self.assertEqual(out["kind"], "rpi")

    def test_no_provider_left_is_refused_with_a_clear_message_and_nothing_starts(self):
        path = self.tmp / "tiers.toml"
        path.write_text(
            '[settings]\norder = ["agy", "claude"]\n[providers.agy]\nusage = "agy"\n[providers.claude]\nusage = "claude"\n'
            '[[row]]\nprovider="agy"\ntier="smart"\nmodel="x"\nkind="agy"\nclient_ok=false\nsecret_guard=false\n'
            '[[row]]\nprovider="claude"\ntier="smart"\nmodel="c/x"\nkind="rpi"\nclient_ok=false\nsecret_guard=true\n'
            '[[row]]\nprovider="agy"\ntier="mid"\nmodel="y"\nkind="agy"\nclient_ok=false\nsecret_guard=false\n')
        env = dict(self.env, HERDR_CLI_TIERS=str(path))
        started = []
        message = self.refused(self.start, ["lane", "--tier", "smart"], "wA:t2", cwd=self.projects / "acme", env=env, started=started,
                               code="TIER_NO_PROVIDER")
        self.assertIn("no provider is allowed here", message)
        self.assertIn("client project", message)
        message = self.refused(self.start, ["lane", "--tier", "mid", "--secrets"], "wT:t1", env=env, started=started, code="TIER_NO_PROVIDER")
        self.assertIn("only pi/rpi kinds", message)
        self.assertEqual(started, [])

    def test_refusal_is_a_json_error_with_exit_1(self):
        out = io.StringIO()
        with patch.dict(MOD.os.environ, dict(self.env, HERDR_CLI_TIERS="/nonexistent.toml"), clear=True), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "p1", "cwd": str(self.tools)}), \
             patch.object(MOD.sys, "stdout", out):
            code = MOD.main(["start", "lane", "--tab", "wT:t1", "--tier", "smart"])
        body = json.loads(out.getvalue())
        self.assertEqual((code, body["ok"], body["code"]), (1, False, "TIER_CONFIG"))


class ProductionAppTest(TierWorld):
    """Nov 26: --tier gave agy to lanes in app repos with production runners and deploys (crime, permits), and to a
    Maps lane whose folder (an app repo) and workspace were not marked client. A repo with config/deploy.yml keeps only
    pi/rpi kinds, and the skip prints one line with the reason."""

    def app(self, name="shop"):
        repo = self.projects / name
        (repo / "config").mkdir(parents=True, exist_ok=True)
        (repo / "config" / "deploy.yml").write_text("service: x\n")
        return repo

    def test_app_repo_with_deploy_file_keeps_only_rpi_and_says_why(self):
        repo = self.app()
        for tier in MOD.TIERS:
            started = []
            out = self.start(["lane", "--tier", tier], "wT:t1", cwd=repo, started=started)
            self.assertEqual(out["kind"], "rpi", tier)
            self.assertTrue(all(c["provider"] in ("claude", "codex", "fireworks") for c in out["compared"]))
            self.assertIn("production app", out["filters"][0])
            self.assertEqual(started[0][1], "rpi")
            lines = self.stderr.getvalue().splitlines()
            self.assertEqual(len(lines), 1, lines)
            self.assertIn("--tier skips agy", lines[0])
            self.assertIn(str(repo / "config" / "deploy.yml"), lines[0])

    def test_subfolder_of_an_app_repo_counts(self):
        repo = self.app()
        (repo / "app" / "models").mkdir(parents=True)
        out = self.start(["lane", "--tier", "mid"], "wT:t1", cwd=repo / "app" / "models")
        self.assertEqual(out["kind"], "rpi")

    def test_git_worktree_of_an_app_repo_counts(self):
        repo = self.app()
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
        git("init", "-q")
        git("add", "-A")
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x")
        wt = self.tmp / "worktrees" / "shop" / "lane"
        git("worktree", "add", "-q", str(wt))
        (wt / "config" / "deploy.yml").unlink()  # even if the worktree itself lacks it, the main checkout has it
        out = self.start(["lane", "--tier", "mid"], "wT:t1", cwd=wt)
        self.assertEqual(out["kind"], "rpi")
        self.assertIn("production app", out["filters"][0])

    def test_maps_lane_case_non_client_workspace_and_folder_but_an_app_repo(self):
        # the lane ran in a non-client workspace (misc lane here) and a non-client app repo; grok and agy had the most quota
        repo = self.app("places")
        env = dict(self.env, HERDR_WORKSPACE_ID="wM", HERDR_TAB_ID="wM:t1")
        out = self.start(["geo-lane", "--tier", "mid"], "wM:t2", cwd=repo, env=env)
        self.assertEqual(out["kind"], "rpi")
        self.assertEqual(out["provider"], "codex")

    def test_folder_without_deploy_file_keeps_all_and_prints_nothing(self):
        out = self.start(["lane", "--tier", "c"], "wT:t1")
        self.assertEqual(out["provider"], "grok")
        self.assertEqual(self.stderr.getvalue(), "")

    def test_client_and_secret_skips_print_one_line_too(self):
        self.start(["lane", "--tier", "c"], "wA:t2", cwd=self.projects / "acme")
        lines = self.stderr.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("skips agy, grok: client project", lines[0])
        self.start(["lane", "--tier", "c", "--secrets"], "wT:t1")
        self.assertIn("skips agy, grok: secret lane (--secrets was passed)", self.stderr.getvalue())

    def test_rpi_pick_prints_nothing_when_nothing_is_skipped(self):
        self.start(["lane", "--tier", "smart"], "wT:t1", usage=usage_json(codex=95, grok=10, agy=(20, 20)))
        self.assertEqual(self.stderr.getvalue(), "")


class BusyPaneTest(TierWorld):
    """pc_97e72126: start --tab with the caller's own tab id took over the manager pane. start refuses a pane that
    already runs an agent and the caller's own tab, unless --replace."""

    def test_pane_with_a_live_agent_is_refused_and_nothing_starts(self):
        for kind in ("pi", "rpi", "agy"):
            self.agents = [{"pane_id": "p1", "tab_id": "wT:t1", "agent": "pi", "name": "boss", "agent_status": "idle"}]
            started = []
            msg = self.refused(self.start, ["lane", "--kind", kind], "wT:t1", started=started, code="PANE_BUSY")
            self.assertIn("already runs pi agent boss", msg)
            self.assertIn("--replace", msg)
            self.assertIn("--dry-run", msg)
            self.assertIn("new tab", msg)
            self.assertEqual(started, [])

    def test_busy_pane_is_refused_with_tier_too(self):
        self.agents = [{"pane_id": "p1", "tab_id": "wT:t1", "agent": "rpi", "name": "x", "agent_status": "working"}]
        started = []
        self.refused(self.start, ["lane", "--tier", "mid"], "wT:t1", started=started, code="PANE_BUSY")
        self.assertEqual(started, [])

    def test_replace_starts_anyway(self):
        self.agents = [{"pane_id": "p1", "tab_id": "wT:t1", "agent": "pi", "name": "boss", "agent_status": "idle"}]
        self.fg = [{"pid": 700, "name": "node", "argv0": "pi"}]
        started = []
        self.start(["lane", "--kind", "pi", "--replace"], "wT:t1", started=started)
        self.assertEqual(started, [("lane", "pi", [])])
        self.assertEqual(self.events, [("signal", 700, MOD.signal.SIGTERM), ("start", "lane")])

    def test_plain_start_refuses_a_pane_that_is_not_at_a_shell_prompt(self):
        # herdr lists no agent, but a program holds the pane: typing the launcher would go into that program
        self.fg = [{"pid": 800, "name": "vim"}]
        started = []
        msg = self.refused(self.start, ["lane", "--kind", "rpi"], "wT:t1", started=started, code="PANE_NOT_AT_PROMPT")
        self.assertIn("vim 800", msg)
        self.assertEqual((started, self.events), ([], []))


    def test_another_tab_from_inside_herdr_is_fine(self):
        env = dict(self.env, HERDR_TAB_ID="wT:t2", HERDR_WORKSPACE_ID="wT")
        started = []
        self.start(["lane", "--kind", "pi"], "wT:t1", env=env, started=started)
        self.assertEqual(started, [("lane", "pi", [])])

    def test_plain_shell_pane_and_failed_start_of_the_same_name_are_not_busy(self):
        for row in ({"pane_id": "p1", "agent": None, "name": None},
                    {"pane_id": "p1", "agent": "agy", "name": "lane", "agent_status": "blocked"},
                    {"pane_id": "p1", "agent": "pi", "name": "lane", "launch_pending": True},
                    {"pane_id": "p9", "agent": "pi", "name": "other", "agent_status": "idle"}):
            self.agents = [row]
            started = []
            self.start(["lane", "--kind", "pi"], "wT:t1", started=started)
            self.assertEqual(started, [("lane", "pi", [])], row)

    def test_blocked_agent_with_another_name_is_busy(self):
        self.agents = [{"pane_id": "p1", "agent": "agy", "name": "gem", "agent_status": "blocked"}]
        self.refused(self.start, ["lane", "--kind", "pi"], "wT:t1", code="PANE_BUSY")


class ReplaceTest(TierWorld):
    """pc_6d93e3e0 (Nov 28): `start NAME --tab T --tier mid --secrets --replace` on a tab with a busy rpi typed the
    launcher into the running rpi's input box. --replace must stop the agent by its exact PIDs (read from herdr), wait for
    the shell prompt, then start; if no prompt, refuse and type nothing. Never type into a running agent."""

    BUSY_RPI = [{"pid": 3734, "name": "rpi", "argv0": "rpi"}, {"pid": 1914, "name": "bash", "argv0": "bash"}]

    def setUp(self):
        super().setUp()
        self.agents = [{"pane_id": "p1", "tab_id": "wT:t1", "agent": "rpi", "name": "old", "agent_status": "working"}]
        self.fg = list(self.BUSY_RPI)

    def test_replace_on_a_busy_rpi_stops_its_exact_pids_then_starts(self):
        started = []
        out = self.start(["lane", "--tier", "mid", "--secrets", "--replace"], "wT:t1", started=started)
        term = MOD.signal.SIGTERM
        self.assertEqual(self.events, [("signal", 3734, term), ("signal", 1914, term), ("start", "lane")])
        self.assertNotIn(self.SHELL, [e[1] for e in self.events if e[0] == "signal"])
        self.assertEqual(started[0][:2], ("lane", "rpi"))
        self.assertEqual(out["replaced"], {"agent": "rpi", "name": "old", "pids": [3734, 1914]})
        # nothing was typed into the pane by herdr-cli itself before the agent was gone
        self.assertFalse([c for c in self.calls if c[:2] in (["pane", "send-text"], ["pane", "run"], ["agent", "prompt"])])

    def test_replace_that_cannot_reach_a_prompt_is_refused_and_nothing_starts(self):
        self.ignores_term = True
        started = []
        msg = self.refused(self.start, ["lane", "--kind", "rpi", "--replace"], "wT:t1", started=started, code="REPLACE_NO_PROMPT")
        self.assertIn("3734", msg)
        self.assertIn("Nothing was typed", msg)
        self.assertEqual(started, [])
        self.assertFalse([e for e in self.events if e[0] == "signal" and e[2] != MOD.signal.SIGTERM])

    def test_replace_with_unreadable_process_info_stops_nothing(self):
        self.process_info_broken = True
        started = []
        self.refused(self.start, ["lane", "--kind", "rpi", "--replace"], "wT:t1", started=started, code="REPLACE_NO_PROMPT")
        self.assertEqual((started, self.events), ([], []))

    def test_replace_never_stops_a_program_herdr_does_not_list_as_an_agent(self):
        self.agents = []
        self.fg = [{"pid": 800, "name": "vim"}]
        started = []
        msg = self.refused(self.start, ["lane", "--kind", "pi", "--replace"], "wT:t1", started=started, code="REPLACE_NOT_AGENT")
        self.assertIn("vim 800", msg)
        self.assertEqual((started, self.events), ([], []))

    def test_replace_refuses_to_stop_the_agent_running_this_command(self):
        self.ancestors = [5, 1914, 1]
        started = []
        self.refused(self.start, ["lane", "--kind", "pi", "--replace"], "wT:t1", started=started, code="REPLACE_OWN_AGENT")
        self.assertEqual((started, self.events), ([], []))

    def test_replace_releases_an_agent_row_herdr_still_holds_after_exit(self):
        self.row_lingers = True
        started = []
        self.start(["lane", "--kind", "pi", "--replace"], "wT:t1", started=started)
        self.assertTrue([c for c in self.calls if c[:2] == ["pane", "release-agent"]])
        self.assertEqual(started, [("lane", "pi", [])])

    def test_replace_on_a_pane_already_at_the_prompt_stops_nothing(self):
        self.agents, self.fg = [], []
        started = []
        out = self.start(["lane", "--kind", "pi", "--replace"], "wT:t1", started=started)
        self.assertEqual(self.events, [("start", "lane")])
        self.assertNotIn("replaced", out)

    def test_dry_run_prints_the_pick_and_touches_nothing(self):
        started = []
        out = self.start(["lane", "--tier", "mid", "--secrets", "--replace", "--dry-run"], "wT:t1", started=started,
                         usage=usage_json(claude=(99, 99), codex=3))
        self.assertTrue(out["dry_run"])
        self.assertEqual((out["provider"], out["kind"]), ("claude", "rpi"))
        self.assertEqual(out["pane"]["agent"], {"agent": "rpi", "name": "old", "status": "working"})
        self.assertEqual(out["pane"]["would_stop_pids"], [3734, 1914])
        self.assertFalse(out["pane"]["at_shell_prompt"])
        self.assertEqual((started, self.events), ([], []))

    def test_own_tab_is_refused_even_with_no_agent_row(self):
        env = dict(self.env, HERDR_TAB_ID="wT:t1", HERDR_WORKSPACE_ID="wT")
        started = []
        msg = self.refused(self.start, ["lane", "--kind", "pi"], "wT:t1", env=env, started=started, code="OWN_TAB")
        self.assertIn("your own tab", msg)
        self.assertEqual(started, [])
        self.start(["lane", "--kind", "pi", "--replace"], "wT:t1", env=env, started=started)
        self.assertEqual(started, [("lane", "pi", [])])

class GrokKindTest(TierWorld):
    """--kind grok: herdr starts it natively. Same client block as agy; never a secret lane."""

    GROK = {"name": "gk", "tab_id": "wT:t1", "pane_id": "p1", "agent": "grok"}

    def start_grok(self, tab, cwd, extra=(), **kw):
        return self.start(["gk", "--kind", "grok", *extra], tab, cwd=cwd, **kw)

    def test_grok_start_uses_herdr_agent_start_kind_grok_with_the_model(self):
        calls = []
        pane = {"pane_id": "p1", "cwd": str(self.tools)}
        with patch.dict(MOD.os.environ, self.env, clear=True), \
             patch.object(MOD, "herdr", side_effect=lambda a, timeout=None: calls.append(list(a)) or self.fake_herdr(a)), \
             patch.object(MOD, "pane_for_tab", return_value=pane), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_start(["gk", "--tab", "wT:t1", "--kind", "grok", "--model", "grok-4.6"])
        starts = [c for c in calls if c[:2] == ["agent", "start"]]
        self.assertEqual(starts, [["agent", "start", "gk", "--kind", "grok", "--pane", "p1", "--", "--model", "grok-4.6"]])
        self.assertEqual(out, {"tab_id": "wT:t1", "name": "gk", "kind": "grok"})
        self.assertNotIn("grok", MOD.PANE_SEND_KINDS)

    def test_grok_start_in_a_client_project_is_refused_and_nothing_starts(self):
        for cwd in (self.projects / "acme", self.projects / "acme" / "app", self.projects / "acme-api"):
            started = []
            message = self.refused(self.start_grok, "wT:t1", cwd, started=started, code="GROK_BLOCK")
            self.assertIn("client project", message)
            self.assertIn("grok refused", message)
            self.assertEqual(started, [])

    def test_grok_start_outside_clients_is_allowed(self):
        started = []
        self.start_grok("wT:t1", self.tools, started=started)
        self.assertEqual(started, [("gk", "grok", [])])

    def test_grok_with_secrets_is_refused(self):
        started = []
        message = self.refused(self.start_grok, "wT:t1", self.tools, extra=["--secrets"], started=started, code="GROK_BLOCK")
        self.assertIn("no secret guard", message)
        self.assertEqual(started, [])

    def test_grok_on_a_manager_or_hq_tab_is_refused(self):
        for tab in ("wM:t1", "wA:t1", "wH:t1", "wH:t3", "wT:t2"):
            started = []
            self.refused(self.start_grok, tab, self.tools, started=started, code="GROK_BLOCK")
            self.assertEqual(started, [], tab)

    def test_grok_named_like_a_manager_is_refused(self):
        self.refused(self.start, ["misc", "--kind", "grok"], "wT:t1", code="GROK_BLOCK")

    def test_grok_start_with_no_managers_file_fails_closed(self):
        self.refused(self.start_grok, "wT:t1", self.tools, env={"HOME": str(self.tmp)}, code="GROK_BLOCK")

    def test_pi_and_rpi_still_start_in_a_client_project_and_on_manager_tabs(self):
        for kind in ("pi", "rpi"):
            started = []
            self.start(["gk", "--kind", kind], "wA:t1", cwd=self.projects / "acme", started=started)
            self.assertEqual(started, [("gk", kind, [])])

    def test_agy_with_secrets_is_refused_too(self):
        self.refused(self.start, ["gem", "--kind", "agy", "--secrets"], "wT:t1", code="AGY_BLOCK")

    # spawn

    def spawn(self, argv, workspace_id, **kw):
        def fake(args, timeout=None):
            if args[:2] == ["pane", "list"]:
                return {"panes": [{"tab_id": "wX:t1", "pane_id": "p1", "cwd": str(self.tools)}]}
            return self.fake_herdr(args)

        started = []
        with patch.dict(MOD.os.environ, self.env, clear=True), \
             patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "resolve_workspace", side_effect=lambda token: next(w for w in self.SPACES if w["label"] == token)), \
             patch.object(MOD, "start_on_pane", side_effect=lambda name, kind, pane_id, **k: started.append((name, kind, k.get("extra")))), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_spawn(argv)
        return out, started

    def test_spawn_grok_with_cwd_in_a_client_project_is_refused_before_a_tab_is_made(self):
        self.refused(self.spawn, ["gk", "--workspace", "tools", "--kind", "grok", "--cwd", str(self.projects / "acme")], "wT", code="GROK_BLOCK")
        self.assertFalse([c for c in self.calls if c[:2] == ["tab", "create"]])

    def test_spawn_grok_in_a_client_workspace_is_refused(self):
        self.refused(self.spawn, ["gk", "--workspace", "acme", "--kind", "grok"], "wA", code="GROK_BLOCK")

    def test_spawn_grok_in_the_hq_workspace_is_refused(self):
        self.refused(self.spawn, ["gk", "--workspace", "hq", "--kind", "grok", "--cwd", str(self.tools)], "wH", code="GROK_BLOCK")

    def test_spawn_grok_outside_clients_is_allowed(self):
        out, started = self.spawn(["gk", "--workspace", "tools", "--kind", "grok", "--cwd", str(self.tools)], "wT")
        self.assertEqual((out["kind"], started), ("grok", [("gk", "grok", [])]))

    # send and ask

    def send(self, fn, sender_tab, sender_ws):
        self.agents = [self.GROK]
        self.fg = [{"pid": 200, "name": "grok"}]  # the agent runs in the pane (send refuses a bare shell)
        env = dict(self.env, HERDR_TAB_ID=sender_tab, HERDR_WORKSPACE_ID=sender_ws)
        prompts = []

        def fake(args, timeout=None):
            if args[:2] == ["agent", "prompt"]:
                prompts.append(list(args))
            return self.fake_herdr(args)

        with patch.dict(MOD.os.environ, env, clear=True), \
             patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            fn(["gk", "--no-prefix", "hello"])
        return prompts

    def test_send_to_grok_from_a_client_manager_workspace_is_refused_and_nothing_is_sent(self):
        prompts = []
        with self.assertRaises(MOD.HerdrError) as caught:
            prompts = self.send(MOD.cmd_send, "wA:t1", "wA")
        self.assertEqual(caught.exception.code, "GROK_BLOCK")
        self.assertIn("client workspace acme", str(caught.exception))
        self.assertEqual(prompts, [])
        self.assertFalse([c for c in self.calls if c[:2] == ["agent", "prompt"]])

    def test_ask_to_grok_from_a_client_manager_workspace_is_refused(self):
        with self.assertRaises(MOD.HerdrError) as caught:
            self.send(MOD.cmd_ask, "wA:t2", "wA")
        self.assertEqual(caught.exception.code, "GROK_BLOCK")

    def test_send_to_grok_from_misc_reaches_herdr(self):
        workspace_id = self.SPACES[0]["workspace_id"]
        prompts = self.send(MOD.cmd_send, f"{workspace_id}:t1", workspace_id)
        self.assertEqual(prompts, [["agent", "prompt", self.GROK["pane_id"], "hello"]])

    def test_send_to_a_pi_tab_from_a_client_manager_is_unaffected(self):
        self.agents = [dict(self.GROK, agent="pi")]
        self.fg = [{"pid": 200, "name": "pi"}]
        env = dict(self.env, HERDR_TAB_ID="wA:t1", HERDR_WORKSPACE_ID="wA")
        with patch.dict(MOD.os.environ, env, clear=True), \
             patch.object(MOD, "herdr", side_effect=self.fake_herdr), \
             patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            MOD.cmd_send(["gk", "--no-prefix", "hello"])
        self.assertTrue([c for c in self.calls if c[:2] == ["agent", "prompt"]])

    def test_help_names_tier_and_grok(self):
        for text in ("--tier s|a|b|c", "grok = the Grok CLI", "tiers.toml", "keeps only pi/rpi rows", "TIER_NO_PROVIDER",
                     "herdr-cli spawn <name> --workspace ID|label --tier s|a|b|c"):
            self.assertIn(text, MOD.USAGE)


class SpawnTierTest(TierWorld):
    """spawn --tier creates the tab with no auto-start, stops any herdr auto-start safely, picks and starts the tier."""

    def spawn(self, argv, ws="wT", cwd=None, usage=None, env=None, auto_start=False, delayed_auto_start=False,
              ignores_term=False, row_lingers=False):
        self.cwd = cwd or self.tools
        self.events = []
        self.calls = []
        self.ignores_term = ignores_term
        self.row_lingers = row_lingers
        self.agents = []
        self.fg = []
        created_tab = {"tab_id": f"{ws}:t99", "label": argv[0]}
        self.TABS = {k: list(v) for k, v in self.TABS.items()}
        self.TABS[ws].append((created_tab["tab_id"], argv[0]))
        started = []
        providers = usage_json(codex=92, grok=100, agy=(93, 98)) if usage is None else usage
        state = {"created": False, "prompt_checks": 0}

        def fake_herdr(args, timeout=None):
            self.calls.append(list(args))
            if args[:2] == ["tab", "create"]:
                state["created"] = True
                if auto_start:
                    self.agents = [{"pane_id": "p99", "tab_id": created_tab["tab_id"], "agent": "pi", "name": None}]
                    self.fg = [{"pid": 710, "name": "node", "argv0": "pi"}]
                elif delayed_auto_start:
                    self.fg = [{"pid": 711, "name": "node", "argv0": "pi"}]
                return {"tab": created_tab, "root_pane": {"pane_id": "p99", "cwd": str(self.cwd)}}
            if args[:2] == ["pane", "process-info"]:
                state["prompt_checks"] += 1
                if delayed_auto_start and not self.agents and state["prompt_checks"] >= 1:
                    self.agents = [{"pane_id": "p99", "tab_id": created_tab["tab_id"], "agent": "pi", "name": None}]
                return {"process_info": {"pane_id": "p99", "shell_pid": self.SHELL,
                        "foreground_process_group_id": self.fg[-1]["pid"] if self.fg else self.SHELL,
                        "foreground_processes": self.fg or [{"pid": self.SHELL, "name": "zsh"}]}}
            if args[:2] == ["pane", "release-agent"] and args[2] == "p99":
                self.agents = []
                return {}
            return self.fake_herdr(args, timeout=timeout)

        def fake_signal(pid, sig):
            self.events.append(("signal", pid, sig))
            if self.ignores_term:
                return
            self.fg = [p for p in self.fg if p["pid"] != pid]
            if not self.fg and not self.row_lingers:
                self.agents = [a for a in self.agents if a.get("pane_id") != "p99"]

        def fake_start(name, kind, pane_id, **kw):
            self.events.append(("start", name, kind))
            started.append((name, kind, kw.get("extra")))

        self.stderr = io.StringIO()
        moves = []
        with patch.dict(MOD.os.environ, self.env if env is None else env, clear=True), \
             patch.object(MOD.sys, "stderr", self.stderr), \
             patch.object(MOD, "herdr", side_effect=fake_herdr), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "p99", "cwd": str(self.cwd)}), \
             patch.object(MOD, "fetch_usage", return_value=(providers, {}, None)), \
             patch.object(MOD, "start_on_pane", side_effect=fake_start), \
             patch.object(MOD, "signal_pid", side_effect=fake_signal), \
             patch.object(MOD, "ancestor_pids", return_value=[1, 2]), \
             patch.object(MOD, "socket_call", side_effect=lambda m, p: moves.append((m, p)) or {}), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_spawn(argv)
        return out, started, moves

    def test_spawn_tier_creates_tab_with_no_auto_start_and_starts_only_picked_agent(self):
        usage = usage_json(codex=95, grok=10, agy=(20, 20))
        usage["claude"] = collector_claude(50)
        out, started, _ = self.spawn(["lane", "--workspace", "tools", "--tier", "a", "--cwd", str(self.tools)], usage=usage)
        self.assertEqual(started, [("lane", "rpi", ["--model", "cliproxy-codex/gpt-6.2-astra", "--thinking", "high"])])
        self.assertEqual((out["tab_id"], out["name"], out["kind"], out["provider"], out["tier"]),
                         ("wT:t99", "lane", "rpi", "codex", "a"))
        self.assertIn("codex 95% left", out["why"])
        self.assertTrue({"compared", "filters", "model", "effort"}.issubset(out))
        self.assertEqual(len([c for c in self.calls if c[:2] == ["tab", "create"]]), 1)
        self.assertEqual(self.events, [("start", "lane", "rpi")])

    def test_spawn_tier_secrets_and_client_workspace_keep_only_rpi(self):
        out, started, _ = self.spawn(["lane", "--workspace", "tools", "--tier", "mid", "--secrets"])
        self.assertEqual((out["kind"], started[0][1]), ("rpi", "rpi"))
        self.assertIn("--secrets", out["filters"][0])
        # Without --cwd in a client workspace, spawn reads root_pane cwd and applies client filters
        out, started, _ = self.spawn(["lane", "--workspace", "acme", "--tier", "dumb"], ws="wA", cwd=self.projects / "acme")
        self.assertEqual((out["kind"], started[0][1]), ("rpi", "rpi"))
        self.assertIn("client project", out["filters"][0])

    def test_spawn_tier_with_deploy_file_and_hq_workspace_skips_agy_and_grok(self):
        repo = self.projects / "places"
        (repo / "config").mkdir(parents=True)
        (repo / "config" / "deploy.yml").write_text("service: places\n")
        out, _, _ = self.spawn(["geo", "--workspace", "tools", "--tier", "c", "--cwd", str(repo)])
        self.assertEqual(out["kind"], "rpi")
        self.assertIn("--tier skips agy, grok", self.stderr.getvalue())
        out, _, _ = self.spawn(["role", "--workspace", "hq", "--tier", "c"], ws="wH")
        self.assertEqual(out["kind"], "rpi")

    def test_spawn_tier_stops_herdr_auto_started_pi_by_exact_pids_before_starting(self):
        for kw in ({"auto_start": True}, {"delayed_auto_start": True, "row_lingers": True}):
            with self.subTest(**kw):
                out, started, _ = self.spawn(["lane", "--workspace", "tools", "--tier", "c"], **kw)
                pid = 710 if kw.get("auto_start") else 711
                self.assertEqual(self.events, [("signal", pid, MOD.signal.SIGTERM), ("start", "lane", "grok")])
                self.assertNotIn(self.SHELL, [e[1] for e in self.events if e[0] == "signal"])
                self.assertEqual(out["replaced"], {"agent": "pi", "name": None, "pids": [pid]})
                self.assertEqual(started, [("lane", "grok", ["--model", "grok-4.7", "--reasoning-effort", "high"])])

    def test_spawn_tier_refuses_when_auto_started_agent_does_not_exit(self):
        with self.assertRaises(MOD.HerdrError) as caught:
            self.spawn(["lane", "--workspace", "tools", "--tier", "c"], auto_start=True, ignores_term=True)
        self.assertEqual(caught.exception.code, "REPLACE_NO_PROMPT")
        self.assertFalse([e for e in self.events if e[0] == "start"])

    def test_spawn_tier_with_kind_or_model_or_bad_flag_refused_before_tab_create(self):
        for argv in (
            ["lane", "--workspace", "tools", "--tier", "a", "--kind", "pi"],
            ["lane", "--workspace", "tools", "--tier", "a", "--model", "x/y"],
            ["lane", "--workspace", "tools", "--tier", "genius"],
            ["lane", "--workspace", "tools", "--teir", "a"],
        ):
            with self.subTest(argv=argv):
                self.refused(self.spawn, argv, code="USAGE")
                self.assertFalse([c for c in self.calls if c[:2] == ["tab", "create"]])

    def test_spawn_model_kind_and_index_keep_working(self):
        out, started, moves = self.spawn(["lane", "--workspace", "tools", "--model", "fireworks/x", "--index", "2"])
        self.assertEqual(started, [("lane", "pi", ["--model", "fireworks/x"])])
        self.assertEqual(out["kind"], "pi")
        self.assertNotIn("tier", out)
        self.assertEqual(moves, [("tab.move", {"tab_id": "wT:t99", "insert_index": 2})])


if __name__ == "__main__":
    unittest.main()
