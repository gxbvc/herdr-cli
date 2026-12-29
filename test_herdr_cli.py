#!/usr/bin/env python3
import unittest
import os
import shlex
import json
from unittest.mock import patch, MagicMock
import tempfile
import io
import subprocess

import importlib.machinery
import importlib.util
from pathlib import Path

LOADER = importlib.machinery.SourceFileLoader("agentscli", str(Path(__file__).with_name("herdr-cli")))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
MOD = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(MOD)
MOD.DISABLED_KINDS = {}  # these tests cover agy itself; test_tiers.DisabledKinds checks the real off switch


# herdr pane process-info for a pane whose foreground group is an agent, not the shell (send refuses a bare shell)
AGENT_RUNNING = {"pane_id": "p", "shell_pid": 100, "foreground_process_group_id": 200,
                 "foreground_processes": [{"pid": 200, "name": "agent"}, {"pid": 100, "name": "zsh"}]}


class DefaultHerdrTest(unittest.TestCase):
    def test_a_short_path_falls_back_to_the_home_install(self):
        with tempfile.TemporaryDirectory() as home:
            own = Path(home) / ".local/bin/herdr"
            with patch.object(MOD.shutil, "which", return_value=None):
                self.assertEqual(MOD.default_herdr(home), "herdr")
                own.parent.mkdir(parents=True)
                own.write_text("#!/bin/sh\n")
                own.chmod(0o755)
                self.assertEqual(MOD.default_herdr(home), str(own))
            with patch.object(MOD.shutil, "which", return_value="/x/herdr"):
                self.assertEqual(MOD.default_herdr(home), "herdr")


class PromptArgvTest(unittest.TestCase):
    def test_heading_and_double_dash_stay_one_text_argv(self):
        argv = MOD.prompt_argv("w0:t1", "# Title\n--wait is content")
        self.assertEqual(argv[:3], ["agent", "prompt", "w0:t1"])
        self.assertEqual(argv[3], "# Title\n--wait is content")
        self.assertNotIn("--", argv)

    def test_wait_flags_come_after_text(self):
        argv = MOD.prompt_argv("bot", "hello", wait=True, timeout="5000", until=["idle", "done"])
        self.assertEqual(argv[3], "hello")
        self.assertEqual(argv[4:], ["--wait", "--until", "idle", "--until", "done", "--timeout", "5000"])


class JournalSendTest(unittest.TestCase):
    def test_journal_failure_does_not_fail_successful_file_send(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private-prompt.md"
            path.write_text("private prompt from a file")
            with patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p1"}), \
                 patch.object(MOD, "herdr", return_value={"sent": True}) as herdr, \
                 patch.object(MOD, "journal_send", side_effect=OSError(28, "disk full")), \
                 patch.object(MOD, "emit_ok", return_value=0):
                self.assertEqual(MOD.cmd_send(["w0:tC1", "--no-prefix", "--file", str(path)]), 0)
                self.assertEqual(herdr.call_args.args[0][3], "private prompt from a file")

    def test_journal_path_comes_from_the_env_or_the_setting_file_else_none(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.dict(MOD.os.environ, {"HOME": home}, clear=True):  # Path.home() reads HOME
                self.assertIsNone(MOD.journal_module_path())
                cfg = Path(home) / ".config/herdr-cli"
                cfg.mkdir(parents=True)
                (cfg / "journal").write_text("~/bin/journal.py\n")
                self.assertEqual(MOD.journal_module_path(), Path(home) / "bin/journal.py")
            with patch.dict(MOD.os.environ, {"HOME": home, "HERDR_CLI_JOURNAL": "/opt/j.py"}, clear=True):
                self.assertEqual(MOD.journal_module_path(), Path("/opt/j.py"))

    def test_no_journal_setting_means_no_journal_call(self):
        with patch.object(MOD, "journal_module_path", return_value=None), \
             patch("importlib.util.spec_from_file_location") as spec:
            MOD.journal_send("w0:t1")
            spec.assert_not_called()


class TabSurfaceTest(unittest.TestCase):
    def test_tab_create_has_no_focus_and_no_pane_flag(self):
        argv = MOD.tab_create_argv("w0", cwd="/tmp/proj", label="research")
        self.assertEqual(
            argv,
            ["tab", "create", "--workspace", "w0", "--no-focus", "--cwd", "/tmp/proj", "--label", "research"],
        )
        self.assertNotIn("--pane", argv)
        self.assertNotIn("--focus", argv)

    def test_pane_from_list_is_internal(self):
        pane = MOD.pane_from_list(
            [{"tab_id": "w0:t1", "pane_id": "w0:p1", "cwd": "/tmp"}],
            "w0:t1",
        )
        self.assertEqual(pane["pane_id"], "w0:p1")

    def test_public_tab_hides_pane_id(self):
        row = MOD.public_tab(
            {"workspace_id": "w0", "tab_id": "w0:t1", "label": "research", "agent_status": "idle"},
            {"pane_id": "w0:p1", "cwd": "/tmp/proj", "agent": "pi"},
            {"name": "research", "agent": "pi", "cwd": "/tmp/proj"},
        )
        self.assertNotIn("pane_id", row)
        self.assertEqual(row["tab_id"], "w0:t1")
        self.assertEqual(row["name"], "research")
        self.assertEqual(row["kind"], "pi")


class SpawnLoadTest(unittest.TestCase):
    def run_wait(self, limit, samples):
        env = {} if limit is None else {"HERDR_SPAWN_LOAD_LIMIT": limit}
        now = 0
        reads, sleeps = [], []
        samples = iter(samples)

        def load():
            reads.append(now)
            sample = next(samples)
            if isinstance(sample, OSError):
                raise sample
            return (500, sample, 500)  # the other averages must not matter

        def sleep(seconds):
            nonlocal now
            sleeps.append(seconds)
            now += seconds

        err = io.StringIO()
        with patch.dict(MOD.os.environ, env, clear=True), patch.object(MOD.os, "getloadavg", load), \
             patch.object(MOD.time, "monotonic", lambda: now), patch.object(MOD.time, "sleep", sleep), \
             patch.object(MOD.sys, "stderr", err):
            MOD.wait_for_spawn_load()
        return reads, sleeps, err.getvalue()

    def test_default_polls_until_load_is_at_limit_and_announces_once(self):
        self.assertEqual(self.run_wait(None, [85, 72, 40]),
                         ([0, 10, 20], [10, 10], "waiting: load 85 over limit 40\n"))

    def test_spawns_after_five_minutes_of_high_load(self):
        self.assertEqual(self.run_wait("55", [70] * 30),
                         (list(range(0, 300, 10)), [10] * 30, "waiting: load 70 over limit 55\n"))

    def test_low_load_or_missing_load_data_does_not_wait(self):
        for limit, samples in [("81.5", [80]), (None, [OSError()]), ("NaN", [40]), ("bad", [40])]:
            with self.subTest(limit=limit, samples=samples):
                self.assertEqual(self.run_wait(limit, samples), ([0], [], ""))

    def test_zero_does_not_read_load(self):
        self.assertEqual(self.run_wait("0", []), ([], [], ""))

    def test_spawn_waits_before_creating_tab_except_for_explicit_handoff(self):
        for flags, expected, extra in [([], ["wait", "create"], []),
                                       (["--no-load-wait"], ["create"], []),
                                       (["--", "--no-load-wait"], ["wait", "create"], ["--no-load-wait"])]:
            with self.subTest(flags=flags):
                order = []

                def create(argv):
                    self.assertEqual(argv[:2], ["tab", "create"])
                    order.append("create")
                    return {"tab": {"tab_id": "w0:t1"}, "root_pane": {"pane_id": "w0:p1"}}

                with patch.object(MOD, "wait_for_spawn_load", side_effect=lambda: order.append("wait")), \
                     patch.object(MOD, "resolve_workspace", return_value={"workspace_id": "w0"}), \
                     patch.object(MOD, "herdr", side_effect=create), patch.object(MOD, "stop_auto_started"), \
                     patch.object(MOD, "start_on_pane") as start, patch.object(MOD, "emit_ok"):
                    MOD.cmd_spawn(["worker", "--workspace", "example", *flags])
                    start.assert_called_once_with("worker", "pi", "w0:p1", extra=extra)
                self.assertEqual(order, expected)


class BriefCheckTest(unittest.TestCase):
    """Tasks 12656: a brief path in a message must exist; a relative one is sent as an absolute one."""

    AGENT_ENV = {"CLAUDECODE": "1"}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="brief-test-")
        os.makedirs(os.path.join(self.tmp, "lanes"))
        self.brief = os.path.join(self.tmp, "lanes", "a-b.md")
        Path(self.brief).write_text("x\n")
        env = patch.dict(MOD.os.environ, dict(self.AGENT_ENV, HOME=os.environ.get("HOME", "/")), clear=True)  # an agent caller
        env.start()
        self.addCleanup(env.stop)

    def test_relative_path_becomes_absolute_in_every_form(self):
        for form in ("Read BRIEF: {p}", "brief: {p}", "Brief {p}", "brief file {p}", "Read first: {p}", "Task file {p}",
                     "the brief is {p}", "(brief {p})", "brief: `{p}`"):
            out = MOD.check_briefs("Go. " + form.format(p="lanes/a-b.md") + " Then report.", cwd=self.tmp)
            self.assertIn(self.brief, out, form)
            self.assertEqual(out.count("a-b.md"), 1, form)
            self.assertTrue(out.startswith("Go. ") and out.endswith(" Then report."), form)

    def test_missing_file_is_refused_and_names_the_path(self):
        with self.assertRaises(MOD.HerdrError) as ctx:
            MOD.check_briefs("Read BRIEF: lanes/nope.md", cwd=self.tmp)
        self.assertIn(os.path.join(self.tmp, "lanes", "nope.md"), str(ctx.exception))
        self.assertIn("Nothing was sent", str(ctx.exception))
        self.assertEqual(ctx.exception.code, "USAGE")

    def test_absolute_and_tilde_paths_are_checked_but_kept(self):
        self.assertEqual(MOD.check_briefs(f"brief: {self.brief}", cwd="/"), f"brief: {self.brief}")
        with self.assertRaises(MOD.HerdrError):
            MOD.check_briefs("brief: ~/definitely-not-here-12656/x.md", cwd=self.tmp)
        with patch.dict(MOD.os.environ, {"HOME": self.tmp}):
            self.assertEqual(MOD.check_briefs("brief: ~/lanes/a-b.md", cwd="/"), "brief: ~/lanes/a-b.md")

    def test_text_without_a_brief_path_is_untouched(self):
        for text in ("brief: Sales sweep is done", "see notes.md", "read lanes/a-b.md later", "brief https://x.test/y.md",
                     "the brief was short", "hello"):
            self.assertEqual(MOD.check_briefs(text, cwd=self.tmp), text, text)

    def test_two_briefs_one_missing_names_only_the_missing_one(self):
        with self.assertRaises(MOD.HerdrError) as ctx:
            MOD.check_briefs("brief lanes/a-b.md and task file lanes/gone.md", cwd=self.tmp)
        self.assertIn("gone.md", str(ctx.exception))
        self.assertNotIn("a-b.md (looked", str(ctx.exception))

    def test_read_prompt_inline_file_and_stdin(self):
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            _, text = MOD.read_prompt(["Read", "BRIEF:", "lanes/a-b.md"])
            self.assertIn(self.brief, text)
            msg = Path(self.tmp, "msg.txt")
            msg.write_text("Brief: lanes/a-b.md\n")
            self.assertIn(self.brief, MOD.read_prompt(["--file", str(msg)])[1])
            msg.write_text("Brief: lanes/gone.md\n")
            with self.assertRaises(MOD.HerdrError):
                MOD.read_prompt(["--file", str(msg)])
            with patch.object(MOD.sys, "stdin", io.StringIO("brief lanes/gone.md")), \
                 patch.object(MOD.sys.stdin, "isatty", return_value=False, create=True):
                with self.assertRaises(MOD.HerdrError):
                    MOD.read_prompt([])
            self.assertEqual(MOD.read_prompt(["--allow-missing-brief", "brief", "lanes/gone.md"])[1], "brief lanes/gone.md")
        finally:
            os.chdir(cwd)

    def test_send_refuses_before_any_delivery(self):
        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            with patch.object(MOD, "resolve_send_target", side_effect=AssertionError("must not look up a target")), \
                 patch.object(MOD, "herdr", side_effect=AssertionError("must not call herdr")):
                with self.assertRaises(MOD.HerdrError):
                    MOD.cmd_send(["w0:t1", "Read BRIEF: lanes/gone.md"])
        finally:
            os.chdir(cwd)

    def test_spawn_and_start_check_the_agent_arguments(self):
        out = MOD.check_briefs_argv(["--model", "x", "Read BRIEF: " + self.brief])
        self.assertEqual(out[2], "Read BRIEF: " + self.brief)
        with self.assertRaises(MOD.HerdrError):
            MOD.check_briefs_argv(["Read BRIEF: " + os.path.join(self.tmp, "gone.md")])
        with patch.object(MOD, "herdr", side_effect=AssertionError("no tab before the check")):
            with self.assertRaises(MOD.HerdrError):
                MOD.cmd_spawn(["n", "--workspace", "w0", "--", "Read BRIEF: " + os.path.join(self.tmp, "gone.md")])


class BriefRelayTest(unittest.TestCase):
    """Tasks 12656: a script that relays other people's text (launchd, cron, a plain shell: no agent variable) is never
    refused and its text is never rewritten. A missing brief gives one stderr warning."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="relay-test-")
        Path(self.tmp, "real.md").write_text("x\n")
        env = patch.dict(MOD.os.environ, {"HOME": self.tmp, "PATH": "/usr/bin:/bin"}, clear=True)  # a launchd-like environment
        env.start()
        self.addCleanup(env.stop)
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, self.cwd)

    def test_launchd_like_env_is_not_an_agent(self):
        self.assertFalse(MOD.agent_caller())
        for name in MOD.AGENT_ENV_VARS:
            with patch.dict(MOD.os.environ, {name: "1"}):
                self.assertTrue(MOD.agent_caller(), name)

    def test_missing_brief_is_sent_unchanged_with_one_warning(self):
        text = "Ann wrote: read the brief at plan.md and Read BRIEF: lanes/gone.md"
        err = io.StringIO()
        with patch.object(MOD.sys, "stderr", err):
            self.assertEqual(MOD.check_briefs(text), text)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertIn("Sent unchanged", err.getvalue())

    def test_an_existing_relative_brief_is_not_rewritten_either(self):
        err = io.StringIO()
        with patch.object(MOD.sys, "stderr", err):
            self.assertEqual(MOD.check_briefs("brief: real.md"), "brief: real.md")
        self.assertEqual(err.getvalue(), "")

    def test_router_call_shapes_stdin_file_and_args_are_never_refused(self):
        text = "Ann: Read BRIEF: lanes/gone.md please\n"
        msg = Path(self.tmp, "reply.txt")
        msg.write_text(text)
        with patch.object(MOD.sys, "stderr", io.StringIO()):
            self.assertEqual(MOD.read_prompt(["--file", str(msg)]), ([], text))
            with patch.object(MOD.sys, "stdin", io.StringIO(text)), \
                 patch.object(MOD.sys.stdin, "isatty", return_value=False, create=True):
                self.assertEqual(MOD.read_prompt([]), ([], text))
            self.assertEqual(MOD.read_prompt(["Read", "BRIEF:", "lanes/gone.md"]), ([], "Read BRIEF: lanes/gone.md"))
            self.assertEqual(MOD.check_briefs_argv(["--x", text]), ["--x", text])

    def test_send_and_ask_get_past_the_check_to_the_target_lookup(self):
        class Reached(Exception):
            pass
        for command in (MOD.cmd_send, MOD.cmd_ask):
            with patch.object(MOD, "resolve_send_target", side_effect=Reached), \
                 patch.object(MOD, "resolve_target", side_effect=Reached, create=True), \
                 patch.object(MOD, "herdr", side_effect=Reached), patch.object(MOD.sys, "stderr", io.StringIO()):
                with self.assertRaises(Reached, msg=command.__name__):
                    command(["w0:t1", "--no-prefix", "Read BRIEF: lanes/gone.md"])

    def test_each_pi_marker_alone_makes_an_agent_caller_whatever_its_value(self):
        for name, value in (("PI_CODING_AGENT", "true"), ("AI_AGENT", "pi"), ("PI_SESSION_ID", "abc"), ("PI_CODING_AGENT", "")):
            with patch.dict(MOD.os.environ, {name: value}):
                self.assertTrue(MOD.agent_caller(), name)
                with self.assertRaises(MOD.HerdrError, msg=name):
                    MOD.check_briefs("Read BRIEF: lanes/gone.md")

    def test_an_agent_caller_is_still_refused(self):
        with patch.dict(MOD.os.environ, {"RPI_TOOL_RESULT_HOOK": "x"}):
            with self.assertRaises(MOD.HerdrError):
                MOD.check_briefs("Read BRIEF: lanes/gone.md")


class StaleCheckoutTest(unittest.TestCase):
    """Tasks 12656: spawn --cwd warns (never refuses) when the default branch is behind origin. Local refs only."""

    def git(self, folder, *args):
        subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True,
                       env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))

    def make(self, behind):
        root = tempfile.mkdtemp(prefix="stale-test-")
        origin, clone = os.path.join(root, "origin"), os.path.join(root, "clone")
        os.makedirs(origin)
        self.git(origin, "init", "-q", "-b", "main")
        self.git(origin, "commit", "-q", "--allow-empty", "-m", "one")
        subprocess.run(["git", "clone", "-q", origin, clone], check=True, capture_output=True)
        for n in range(behind):
            self.git(origin, "commit", "-q", "--allow-empty", "-m", f"more {n}")
        if behind:
            self.git(clone, "fetch", "-q")  # the refs are local now; the warning itself never fetches
        return clone

    def test_counts_commits_behind(self):
        self.assertEqual(MOD.stale_checkout_count(self.make(3)), ("main", 3))

    def test_up_to_date_and_non_git_and_missing_are_quiet(self):
        self.assertIsNone(MOD.stale_checkout_count(self.make(0)))
        self.assertIsNone(MOD.stale_checkout_count(tempfile.mkdtemp()))
        self.assertIsNone(MOD.stale_checkout_count("/no/such/folder-12656"))

    def test_never_fetches(self):
        clone = self.make(2)
        seen = []
        real = MOD.run_git
        with patch.object(MOD, "run_git", lambda a, t, **k: seen.append(a[0]) or real(a, t, **k)):
            MOD.stale_checkout_count(clone)
        self.assertTrue(seen)
        self.assertNotIn("fetch", seen)
        self.assertNotIn("pull", seen)

    def test_warning_is_one_line_on_stderr_and_never_raises(self):
        err = io.StringIO()
        with patch.object(MOD.sys, "stderr", err):
            MOD.warn_stale_checkout(self.make(63))
            MOD.warn_stale_checkout(self.make(0))
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("is 63 commits behind origin/main", lines[0])
        with patch.object(MOD, "stale_checkout_count", side_effect=None, return_value=("main", 1)), patch.object(MOD.sys, "stderr", io.StringIO()) as e2:
            MOD.warn_stale_checkout("x")
        self.assertIn("1 commit behind", e2.getvalue())

    def test_a_git_that_hangs_is_quiet(self):
        with patch.object(MOD, "run_git", side_effect=subprocess.TimeoutExpired("git", 5)):
            self.assertIsNone(MOD.stale_checkout_count(tempfile.mkdtemp()))


class RealPlaceTest(unittest.TestCase):
    """A moved tab keeps its old ids in the environment; the tool must use herdr's (Dec 28, 2026)."""

    OLD = {"HERDR_PANE_ID": "w0:p9", "HERDR_TAB_ID": "w0:t9", "HERDR_WORKSPACE_ID": "w0"}
    NOW = {"pane_id": "w5:p1", "tab_id": "w5:t1", "workspace_id": "w5"}

    def place(self, env=None, pane=None, shell=None, error=None):
        def fake(args, timeout=None):
            if error:
                raise MOD.HerdrError("gone", "HERDR")
            return {"pane": self.NOW if pane is None else pane} if args[:2] == ["pane", "get"] else \
                   {"process_info": {"shell_pid": os.getppid() if shell is None else shell}}
        with patch.dict(MOD.os.environ, self.OLD if env is None else env, clear=True), patch.object(MOD, "herdr", side_effect=fake):
            MOD.use_real_place()
            return MOD.os.environ.get("HERDR_PANE_ID"), MOD.os.environ.get("HERDR_TAB_ID"), MOD.os.environ.get("HERDR_WORKSPACE_ID")

    def test_a_moved_tab_gets_its_real_ids(self):
        self.assertEqual(self.place(), ("w5:p1", "w5:t1", "w5"))

    def test_nothing_changes_without_proof(self):
        old = ("w0:p9", "w0:t9", "w0")
        self.assertEqual(self.place(shell=999999), old)      # that pane's shell is no parent of this process
        self.assertEqual(self.place(error=True), old)
        self.assertEqual(self.place(pane={}), old)
        self.assertEqual(self.place(env=dict(self.OLD, TMUX="x")), old)
        self.assertEqual(self.place(env={}), (None, None, None))

    def test_send_looks_first_and_list_does_not(self):
        for command, times in (("send", 1), ("ask", 1), ("spawn", 1), ("start", 1), ("list", 0)):
            with patch.object(MOD, "use_real_place") as look, patch.dict(MOD.COMMANDS, {command: lambda args: 0}), \
                 patch.object(MOD, "test_stop_refuses", return_value=False):
                self.assertEqual(MOD.main([command, "x"]), 0)
            self.assertEqual(look.call_count, times)


class SenderPrefixTest(unittest.TestCase):
    def test_prefix_names_workspace_tab_and_label(self):
        env = {"HERDR_TAB_ID": "w0:tE", "HERDR_WORKSPACE_ID": "wH"}
        with patch.dict(MOD.os.environ, env, clear=False), \
             patch.object(MOD, "workspaces", return_value=[{"workspace_id": "wH", "label": "gov"}]), \
             patch.object(MOD, "tab_info", return_value={"label": "\u2b50 Manager"}):
            self.assertEqual(MOD.sender_prefix("hello"), "[gov w0:tE Manager] ")
            self.assertEqual(MOD.sender_prefix("[gov w0:tE Manager] hello"), "")

    def test_no_prefix_outside_herdr(self):
        with patch.dict(MOD.os.environ, {}, clear=True):
            self.assertEqual(MOD.sender_prefix("hello"), "")

    def test_tmux_ignores_inherited_herdr_tab(self):
        # Security, Nov 16: a tmux watcher inherited the tmux server's HERDR_TAB_ID (another tab).
        env = {"TMUX": "/tmp/tmux-501/default,1724,0", "TMUX_PANE": "%3",
               "HERDR_TAB_ID": "w0:t5H", "HERDR_WORKSPACE_ID": "w0"}
        with patch.dict(MOD.os.environ, env, clear=True), \
             patch.object(MOD, "tmux_session_name", return_value="cui-first-watch"), \
             patch.object(MOD, "workspaces", return_value=[{"workspace_id": "w0", "label": "acme"}]), \
             patch.object(MOD, "tab_info", return_value={"label": "Acme manager"}):
            self.assertEqual(MOD.sender_prefix("WAKE"), "[tmux cui-first-watch] ")
            self.assertEqual(MOD.sender_prefix("[tmux cui-first-watch] WAKE"), "")
            self.assertEqual(MOD.sender_prefix("/new"), "")

    def test_journal_sender_id_matches_header(self):
        with patch.dict(MOD.os.environ, {"TMUX": "x", "HERDR_TAB_ID": "w0:t5H"}, clear=True), \
             patch.object(MOD, "tmux_session_name", return_value="l120-psi"):
            self.assertEqual(MOD.sender_id(), "tmux:l120-psi")
        with patch.dict(MOD.os.environ, {"HERDR_TAB_ID": "w0:tC1"}, clear=True):
            self.assertEqual(MOD.sender_id(), "w0:tC1")
        with patch.dict(MOD.os.environ, {}, clear=True):
            self.assertEqual(MOD.sender_id(), "external")

    def test_tmux_session_lookup_failure(self):
        with patch.dict(MOD.os.environ, {"TMUX": "x"}, clear=True), \
             patch.object(MOD.subprocess, "run", side_effect=Exception("no tmux")):
            self.assertEqual(MOD.sender_prefix("hi"), "[tmux unknown] ")

    def test_lookup_failure_still_gives_ids(self):
        env = {"HERDR_TAB_ID": "w0:tC1", "HERDR_WORKSPACE_ID": "w0"}
        with patch.dict(MOD.os.environ, env, clear=False), \
             patch.object(MOD, "workspaces", side_effect=Exception("down")), \
             patch.object(MOD, "tab_info", side_effect=Exception("down")):
            self.assertEqual(MOD.sender_prefix("hi"), "[w0 w0:tC1] ")


class SendTargetTest(unittest.TestCase):
    # Synthetic IDs. Put the remote match first to exercise list ordering.
    REMOTE = {"name": "worker", "tab_id": "wExample2:t2", "pane_id": "wExample2:p2", "agent": "pi"}
    LOCAL = {"name": "worker", "tab_id": "wExample1:t1", "pane_id": "wExample1:p1", "agent": "pi"}
    OTHER_LOCAL = {"name": "worker", "tab_id": "wExample1:t3", "pane_id": "wExample1:p3", "agent": "pi"}

    def run_send(self, target, env, rows):
        def fake(argv, timeout=None):
            if argv == ["agent", "list"]:
                return {"agents": rows}
            if argv[:2] == ["pane", "process-info"]:
                return {"process_info": AGENT_RUNNING}
            return {"sent": True}

        with patch.dict(MOD.os.environ, env, clear=True), \
             patch.object(MOD, "herdr", side_effect=fake) as herdr, \
             patch.object(MOD, "journal_send") as journal, \
             patch.object(MOD.sys, "stdout", new_callable=io.StringIO) as out:
            code = MOD.main(["send", target, "--no-prefix", "hello"])
        delivery = [call.args[0] for call in herdr.call_args_list
                    if call.args[0] != ["agent", "list"] and call.args[0][:2] != ["pane", "process-info"]]
        return code, json.loads(out.getvalue()), delivery, journal

    def test_duplicate_name_prefers_callers_workspace(self):
        for env in ({"HERDR_WORKSPACE_ID": "wExample1"}, {"HERDR_TAB_ID": "wExample1:t9"}):
            with self.subTest(env=env):
                code, body, delivery, journal = self.run_send("worker", env, [self.REMOTE, self.LOCAL])
                self.assertEqual((code, body["ok"]), (0, True))
                self.assertEqual(delivery, [["agent", "prompt", self.LOCAL["pane_id"], "hello"]])
                journal.assert_called_once_with(self.LOCAL["tab_id"])

    def test_remaining_name_ambiguity_lists_full_tab_ids_and_sends_nothing(self):
        cases = [
            ({}, [self.REMOTE, self.LOCAL], [self.REMOTE, self.LOCAL]),
            ({"HERDR_WORKSPACE_ID": "wExample3"}, [self.REMOTE, self.LOCAL], [self.REMOTE, self.LOCAL]),
            ({"HERDR_WORKSPACE_ID": "wExample1"}, [self.REMOTE, self.LOCAL, self.OTHER_LOCAL],
             [self.LOCAL, self.OTHER_LOCAL]),
            ({"TMUX": "test", "HERDR_WORKSPACE_ID": "wExample1"}, [self.REMOTE, self.LOCAL],
             [self.REMOTE, self.LOCAL]),
        ]
        for env, rows, remaining in cases:
            with self.subTest(env=env):
                code, body, delivery, journal = self.run_send("worker", env, rows)
                self.assertEqual((code, body["code"]), (1, "AMBIGUOUS_TARGET"))
                for row in rows:
                    self.assertEqual(row["tab_id"] in body["error"], row in remaining)
                self.assertEqual(delivery, [])
                journal.assert_not_called()

    def test_short_tab_id_requires_a_full_tab_id_and_sends_nothing(self):
        for target, rows in (("t1", [self.LOCAL]), (":t1", [self.LOCAL]),
                             ("t1", [self.LOCAL, dict(self.REMOTE, name="t1")])):
            with self.subTest(target=target, rows=rows):
                code, body, delivery, journal = self.run_send(target, {"HERDR_WORKSPACE_ID": "wExample1"}, rows)
                self.assertEqual((code, body["code"]), (1, "SHORT_TAB_ID"))
                self.assertIn("full tab ID", body["error"])
                self.assertIn(self.LOCAL["tab_id"], body["error"])
                self.assertEqual(delivery, [])
                journal.assert_not_called()

    def test_unique_remote_name_and_explicit_tab_id_still_work(self):
        env = {"HERDR_WORKSPACE_ID": "wExample1"}
        for target, rows in (("worker", [self.REMOTE]), (self.REMOTE["tab_id"], [self.REMOTE, self.LOCAL])):
            with self.subTest(target=target):
                code, body, delivery, journal = self.run_send(target, env, rows)
                self.assertEqual((code, body["ok"]), (0, True))
                self.assertEqual(delivery, [["agent", "prompt", self.REMOTE["pane_id"], "hello"]])
                journal.assert_called_once_with(self.REMOTE["tab_id"])


class RpiSendTest(unittest.TestCase):
    """herdr 0.9.1 cannot `agent prompt` an rpi tab; send types into the pane and presses Enter."""

    RPI = {"name": "rpi-test", "tab_id": "w0:t2", "pane_id": "w0:p2", "agent": "rpi"}
    PI = {"name": "misc", "tab_id": "w0:tC1", "pane_id": "w0:pC1", "agent": "pi"}

    @staticmethod
    def screen(box=""):
        """An rpi screen: output, the input box between two rules, the status line."""
        return ("some output\n" + "\u2500" * 40 + "\n" + box + "\n" + "\u2500" * 40 + "\n~/proj (main)\n")

    def run_send(self, argv, rows, screens=None):
        """`screens`: the visible screen text each `agent read` returns, in order (the last one repeats). Default: an
        empty input box. `agent read` and `agent list` calls are left out of the returned calls."""
        calls = []
        screens = list(screens or [self.screen()])

        def fake(args, timeout=None):
            calls.append((list(args), timeout))
            if args[:2] == ["agent", "list"]:
                return {"agents": rows}
            if args[:2] == ["agent", "read"]:
                return {"raw": screens.pop(0) if len(screens) > 1 else screens[0]}
            if args[:2] == ["pane", "process-info"]:
                return {"process_info": AGENT_RUNNING}
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_send(argv)
        return out, [c for c in calls if c[0][:2] not in (["agent", "list"], ["agent", "read"], ["pane", "process-info"])]

    def test_fresh_tab_text_left_in_the_box_gets_another_enter(self):
        # pc_156cdc8c, pc_22409c8b: the first Enter was lost; the text sat in the input box
        brief = Path(tempfile.mkdtemp(prefix="brief-")) / "brief.md"  # Tasks 12656: a named brief must exist
        brief.write_text("x\n")
        text = f"Read BRIEF {brief} now"
        out, calls = self.run_send(["rpi-test", "--no-prefix", text], [self.RPI],
                                   screens=[self.screen(), self.screen(text), self.screen(text), self.screen()])
        enters = [c for c in calls if c[0] == ["pane", "send-keys", "w0:p2", "enter"]]
        self.assertEqual(len(enters), 3)
        self.assertEqual(len([c for c in calls if c[0][:2] == ["pane", "send-text"]]), 1, "never retype the text")
        self.assertEqual((out["submitted"], out["enter_retries"]), (True, 2))

    def test_wait_for_the_input_box_before_typing(self):
        order = []

        def fake(args, timeout=None):
            order.append(args[:2])
            if args[:2] == ["agent", "list"]:
                return {"agents": [self.RPI]}
            if args[:2] == ["agent", "read"]:
                drawn = len([o for o in order if o == ["agent", "read"]]) > 3
                return {"raw": self.screen() if drawn else "loading...\n"}
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "journal_send", return_value=None), patch.object(MOD, "emit_ok", side_effect=lambda d: d):
            MOD.cmd_send(["rpi-test", "--no-prefix", "hi there"])
        typed = order.index(["pane", "send-text"])
        self.assertEqual(len([o for o in order[:typed] if o == ["agent", "read"]]), 4)

    def test_text_that_never_leaves_the_box_reports_submitted_false(self):
        text = "stuck message here"
        err = io.StringIO()
        out = None
        with patch.object(MOD.sys, "stderr", err):
            with self.assertRaises(MOD.HerdrError) as caught:
                out, _ = self.run_send(["rpi-test", "--no-prefix", text], [self.RPI], screens=[self.screen(text)])
        self.assertEqual(caught.exception.code, "NOT_SUBMITTED")
        self.assertIsNone(out)
        self.assertEqual(err.getvalue().count("still in the input box"), 1)

    def test_long_text_shown_as_a_paste_marker_counts_as_unsent(self):
        out, _ = self.run_send(["rpi-test", "--no-prefix", "x" * 500], [self.RPI],
                               screens=[self.screen(), self.screen("[paste #1 +30 lines]"), self.screen()])
        self.assertEqual((out["submitted"], out["enter_retries"]), (True, 1))

    def test_unreadable_screen_does_not_claim_success(self):
        out, _ = self.run_send(["rpi-test", "--no-prefix", "hello"], [self.RPI], screens=["no box here\n"])
        self.assertIsNone(out["submitted"])

    def test_rpi_by_name_uses_send_text_then_enter_with_3s_timeouts(self):
        out, calls = self.run_send(["rpi-test", "--no-prefix", "line one\nline two"], [self.RPI])
        self.assertEqual(calls, [(["pane", "send-text", "w0:p2", "line one\nline two"], 3),
                                 (["pane", "send-keys", "w0:p2", "enter"], 3)])
        self.assertEqual(out["kind"], "rpi")

    def test_rpi_by_tab_id(self):
        _, calls = self.run_send(["w0:t2", "--no-prefix", "hi"], [self.RPI])
        self.assertEqual(calls[0][0][:3], ["pane", "send-text", "w0:p2"])

    def test_pi_still_uses_agent_prompt(self):
        _, calls = self.run_send(["misc", "--no-prefix", "hi"], [self.PI])
        self.assertEqual(calls, [(["agent", "prompt", self.PI["pane_id"], "hi"], None)])

    def test_rpi_wait_is_refused(self):
        with self.assertRaises(MOD.HerdrError):
            self.run_send(["rpi-test", "--no-prefix", "--wait", "hi"], [self.RPI])

    def editor_send(self, infos):
        """Send with `process-info` answering from `infos` in order (the last one repeats); returns (error, keys typed)."""
        calls = []

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["agent", "list"]:
                return {"agents": [self.RPI]}
            if args[:2] == ["agent", "read"]:
                return {"raw": self.screen()}
            if args[:2] == ["pane", "process-info"]:
                return {"process_info": infos.pop(0) if len(infos) > 1 else infos[0]}
            return {}

        error = None
        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "journal_send", return_value=None), patch.object(MOD, "emit_ok", side_effect=lambda d: d):
            try:
                MOD.cmd_send(["rpi-test", "--no-prefix", "hello there"])
            except MOD.HerdrError as e:
                error = e
        return error, [c for c in calls if c[:2] in (["pane", "send-text"], ["pane", "send-keys"])]

    @staticmethod
    def with_editor():
        # as herdr listed the frozen tab: macOS nano shows as name `pico`, argv0 `nano`
        extra = {"pid": 28111, "name": "pico", "argv0": "nano", "argv": ["nano", "/tmp/rpi-draft-x.md"]}
        return dict(AGENT_RUNNING, foreground_processes=list(AGENT_RUNNING.get("foreground_processes") or []) + [extra])

    def test_an_editor_in_front_refuses_before_anything_is_typed(self):
        error, typed = self.editor_send([self.with_editor()])
        self.assertEqual(error.code, "EDITOR_OPEN")
        self.assertIn("nano 28111", str(error))
        self.assertEqual(typed, [])

    def test_an_editor_that_opens_during_the_send_is_not_ok(self):
        # calls: shell guard, editor check before, editor check after
        error, typed = self.editor_send([AGENT_RUNNING, AGENT_RUNNING, self.with_editor()])
        self.assertEqual(error.code, "EDITOR_OPEN")
        self.assertEqual(len(typed), 2)

    def test_no_editor_sends_as_before(self):
        error, typed = self.editor_send([AGENT_RUNNING])
        self.assertIsNone(error)
        self.assertEqual(len(typed), 2)

    def test_send_text_failure_never_presses_enter(self):
        calls = []

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["agent", "list"]:
                return {"agents": [self.RPI]}
            if args[:2] == ["pane", "send-text"]:
                raise MOD.HerdrError("herdr timed out", "TIMEOUT")
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD.time, "sleep", return_value=None):
            with self.assertRaises(MOD.HerdrError):
                MOD.cmd_send(["rpi-test", "--no-prefix", "hi"])
        self.assertNotIn(["pane", "send-keys", "w0:p2", "enter"], calls)


class RpiStartTest(unittest.TestCase):
    """herdr 0.9.1 cannot `agent start --kind rpi`: start runs rpi in the pane, waits for it to report, names it."""

    def fake_herdr(self, calls, report_after=1):
        state = {"lists": 0}

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["agent", "list"]:
                state["lists"] += 1
                kind = "rpi" if state["lists"] > report_after else None
                return {"agents": [{"pane_id": "w0:pY4", "tab_id": "w0:tY4", "agent": kind, "name": None}]}
            if args[:2] == ["pane", "list"]:
                return {"panes": [{"pane_id": "w0:pY4", "tab_id": "w0:tY4"}]}
            if args[:2] == ["pane", "process-info"]:  # the pane is at its shell prompt before rpi runs
                return {"process_info": {"shell_pid": 10, "foreground_process_group_id": 10, "foreground_processes": []}}
            return {"agent": {"name": "x"}}

        return fake

    def test_start_rpi_runs_binary_with_model_then_renames(self):
        calls = []
        with patch.object(MOD, "herdr", side_effect=self.fake_herdr(calls)), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:pY4"}), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data), \
             patch.object(MOD, "RPI_SESSIONS", tempfile.mkdtemp()):
            out = MOD.cmd_start(["lane1", "--tab", "w0:tY4", "--kind", "rpi", "--model", "cliproxy-fireworks/glm-5p3-flash"])
        run = [c for c in calls if c[:2] == ["pane", "run"]][0]
        self.assertEqual(run[2], "w0:pY4")
        self.assertIn("rpi-guard/rpi-guarded --model cliproxy-fireworks/glm-5p3-flash --session-dir ", run[3])
        self.assertNotIn(".local/bin/rpi", run[3])  # never the stock, self-updating rpi (Nov 13)
        self.assertIn(["agent", "rename", "w0:pY4", "lane1"], calls)
        self.assertNotIn("start", [c[1] for c in calls if c[0] == "agent"])
        self.assertEqual(out["kind"], "rpi")

    def run_line(self, name, table):
        """The line `start NAME` runs in the pane, with `table` (text, or None for no file) as the start-env file."""
        calls = []
        path = os.path.join(tempfile.mkdtemp(), "start-env.json")
        if table is not None:
            with open(path, "w") as f:
                f.write(table)
        with patch.object(MOD, "herdr", side_effect=self.fake_herdr(calls)), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "START_ENV_FILE", path), \
             patch.object(MOD, "RPI_SESSIONS", tempfile.mkdtemp()):
            MOD.start_rpi_on_pane(name, "w0:pY4")
        return [c for c in calls if c[:2] == ["pane", "run"]][0][3]

    TABLE = json.dumps({"gxbot": {"SOME_KEY_FILE": "~/keys/a b.key"}, "second-tab": {"SOME_KEY_FILE": "~/keys/a b.key"}})

    def test_a_listed_name_starts_with_its_variables(self):
        for name in ("gxbot", "second-tab"):
            words = shlex.split(self.run_line(name, self.TABLE))
            self.assertEqual(words[:2], ["env", "SOME_KEY_FILE=" + os.path.expanduser("~/keys/a b.key")])
            self.assertTrue(words[2].endswith("rpi-guard/rpi-guarded"))

    def test_other_names_and_no_file_start_as_before(self):
        for name, table in (("gxbot-mgr", self.TABLE), ("gxbo", self.TABLE), ("lane1", self.TABLE), ("gxbot", None)):
            line = self.run_line(name, table)
            self.assertNotIn("SOME_KEY_FILE", line)
            self.assertTrue(shlex.split(line)[0].endswith("rpi-guard/rpi-guarded"))

    def test_a_broken_file_stops_the_start(self):
        for table in ("{not json", json.dumps({"gxbot": "x"}), json.dumps({"gxbot": {"A": 1}})):
            with self.assertRaises(MOD.HerdrError):
                self.run_line("gxbot", table)

    def test_start_rpi_times_out_without_report(self):
        calls = []
        with patch.object(MOD, "herdr", side_effect=self.fake_herdr(calls, report_after=10**6)), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:pY4"}), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD.time, "monotonic", side_effect=[0, 0, 5, 30, 30]), \
             patch.object(MOD, "RPI_SESSIONS", tempfile.mkdtemp()):
            with self.assertRaises(MOD.HerdrError):
                MOD.cmd_start(["lane1", "--tab", "w0:tY4", "--kind", "rpi"])
        self.assertFalse(any(c[:2] == ["agent", "rename"] for c in calls))

    def test_pi_start_unchanged_and_model_flag_goes_after_dashdash(self):
        calls = []
        with patch.object(MOD, "herdr", side_effect=lambda a, timeout=None: calls.append(list(a)) or {}), \
             patch.object(MOD, "free_stale_name"), patch.object(MOD, "agent_row", return_value=None), \
             patch.object(MOD, "require_shell_prompt"), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p9"}), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            MOD.cmd_start(["lane2", "--tab", "w0:t9", "--model", "fireworks/x"])
        self.assertEqual(calls, [["agent", "start", "lane2", "--kind", "pi", "--pane", "w0:p9", "--", "--model", "fireworks/x"]])

    def test_old_dashdash_model_form_still_works(self):
        head, extra = MOD.split_extra(["lane3", "--", "--model", "a/b"])
        self.assertEqual((head, extra), (["lane3"], ["--model", "a/b"]))


def reply(model, provider="p"):
    return {"type": "message", "message": {"role": "assistant", "provider": provider, "model": model,
                                            "content": [{"type": "text", "text": "secret words"}]}}


class SessionModelGuardTest(unittest.TestCase):
    """Tasks 17147: no Claude start that continues a session holding non-Anthropic replies."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.rpi, self.pi, self.cwd = root / "rpi", root / "pi", root / "proj"
        for p in (self.rpi, self.pi, self.cwd):
            p.mkdir()
        self.patches = [patch.object(MOD, "RPI_SESSIONS", str(self.rpi)), patch.object(MOD, "PI_SESSIONS", str(self.pi))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def session(self, base, name, records, mtime=None):
        folder = base / MOD.cwd_folder_name(str(self.cwd))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text("".join(json.dumps(r) + "\n" for r in [{"type": "session", "id": "x"}, *records]))
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    def start(self, argv, kind="rpi"):
        started = []
        with patch.object(MOD, "herdr", return_value={}), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p9", "cwd": str(self.cwd)}), \
             patch.object(MOD, "agent_row", return_value=None), \
             patch.object(MOD, "require_shell_prompt"), \
             patch.object(MOD, "pane_process_info", return_value={"shell_pid": 1, "foreground_process_group_id": 1}), \
             patch.object(MOD, "start_on_pane", side_effect=lambda *a, **k: started.append((a, k))), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_start(["lane", "--tab", "w0:t9", "--kind", kind, *argv])
        return out, started

    def assertRefused(self, argv, code="NON_ANTHROPIC_SESSION", kind="rpi"):
        with self.assertRaises(MOD.HerdrError) as ctx:
            self.start(argv, kind=kind)
        self.assertEqual(ctx.exception.code, code)
        return str(ctx.exception)

    def test_family_rule_matches_session_model_scan(self):
        self.assertEqual(MOD.model_family("cliproxy/claude-sonnet-5-5"), "claude")
        self.assertEqual(MOD.model_family("claude-opus-5-5"), "claude")
        self.assertEqual(MOD.model_family("fireworks/accounts/fireworks/models/glm-5p3"), "other")
        self.assertEqual(MOD.model_family(""), "unknown")

    def test_facts_read_model_fields_only(self):
        path = self.session(self.rpi / "lane", "s.jsonl", [reply("glm-5p3"), reply("claude-sonnet-5-5"),
                                                           {"type": "model_change", "provider": "f", "modelId": "kimi-k3"}])
        facts = MOD.session_model_facts(str(path))
        self.assertEqual(facts, {"claude": 1, "non_anthropic": 1, "last_family": "other", "last_model": "kimi-k3"})

    def test_claude_only_session_continues_on_claude(self):
        self.session(self.rpi / "lane", "s.jsonl", [reply("claude-sonnet-5-5")] * 3)
        out, started = self.start(["--model", "cliproxy/claude-sonnet-5-5", "--", "--continue"])
        self.assertEqual(len(started), 1)
        self.assertNotIn("refused", out["session_check"])
        self.assertEqual(out["session_check"]["sessions"][0]["claude"], 3)

    def test_mixed_session_refused_on_claude_and_nothing_starts(self):
        self.session(self.rpi / "lane", "old.jsonl", [reply("claude-x")], mtime=1000)
        self.session(self.rpi / "lane", "new.jsonl", [reply("glm-5p3"), reply("claude-sonnet-5-5")], mtime=2000)
        for flags in (["--continue"], ["-c"]):
            message = self.assertRefused(["--model", "cliproxy/claude-sonnet-5-5", "--", *flags])
            self.assertIn("new.jsonl", message)  # --continue loads the newest file
            self.assertIn("herdr-cli start lane --tab w0:t9 --kind rpi --model cliproxy/claude-sonnet-5-5 --replace", message)
            self.assertNotIn("secret words", message)

    def test_session_path_and_fork_are_checked(self):
        path = self.session(self.rpi / "lane", "s.jsonl", [reply("kimi-k3p1-pro")])
        self.assertRefused(["--model", "claude-opus-5-5", "--", "--session", str(path)])
        self.assertRefused(["--model", "claude-opus-5-5", "--", f"--fork={path}"])

    def test_non_claude_target_may_continue(self):
        self.session(self.rpi / "lane", "s.jsonl", [reply("glm-5p3"), reply("claude-x")])
        out, started = self.start(["--model", "cliproxy-fireworks/glm-5p3", "--", "--continue"])
        self.assertEqual(len(started), 1)
        self.assertNotIn("refused", out["session_check"])

    def test_no_model_flag_follows_the_session_model(self):
        self.session(self.rpi / "lane", "s.jsonl", [reply("claude-x"), reply("glm-5p3")])
        out, started = self.start(["--", "--continue"])  # resumes on glm: allowed
        self.assertEqual(len(started), 1)
        self.session(self.rpi / "lane", "s.jsonl", [reply("glm-5p3"), {"type": "model_change", "modelId": "claude-sonnet-5-5"}])
        self.assertRefused(["--", "--continue"])  # resumes on Claude after a switch: refused

    def test_fresh_start_is_not_checked(self):
        self.session(self.rpi / "lane", "s.jsonl", [reply("glm-5p3")])
        out, started = self.start(["--model", "claude-opus-5-5"])
        self.assertEqual(len(started), 1)
        self.assertNotIn("session_check", out)

    def test_partial_id_lookup_for_pi(self):
        self.session(self.pi, "2026-12-18T10-00-00_ab12cd34-0000.jsonl", [reply("glm-5p3")])
        self.session(self.pi, "2026-12-18T11-00-00_ffff0000-0000.jsonl", [reply("claude-x")])
        message = self.assertRefused(["--model", "claude-opus-5-5", "--", "--session", "ab12cd34"], kind="pi")
        self.assertIn("ab12cd34", message)
        out, started = self.start(["--model", "claude-opus-5-5", "--", "--session", "ffff0000"], kind="pi")
        self.assertEqual(len(started), 1)

    def test_resume_menu_on_claude_is_refused(self):
        self.assertRefused(["--model", "claude-opus-5-5", "--", "--resume"], code="SESSION_NOT_CHECKED")
        out, started = self.start(["--model", "fireworks/glm-5p3", "--", "-r"])
        self.assertEqual(len(started), 1)

    def test_dry_run_reports_the_refusal(self):
        self.session(self.rpi / "lane", "s.jsonl", [reply("glm-5p3")])
        out, started = self.start(["--dry-run", "--model", "claude-opus-5-5", "--", "--continue"])
        self.assertEqual(started, [])
        self.assertTrue(out["dry_run"])
        self.assertEqual(out["session_check"]["refused"], "NON_ANTHROPIC_SESSION")

    def test_spawn_refuses_and_closes_the_new_tab(self):
        self.session(self.rpi / "lane", "s.jsonl", [reply("glm-5p3")])
        calls = []

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["tab", "create"]:
                return {"tab": {"tab_id": "w0:t5"}, "root_pane": {"pane_id": "w0:p5", "cwd": str(self.cwd)}}
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "resolve_workspace", return_value={"workspace_id": "w0"}), \
             patch.object(MOD, "start_on_pane") as start_on_pane:
            with self.assertRaises(MOD.HerdrError) as ctx:
                MOD.cmd_spawn(["lane", "--workspace", "w0", "--kind", "rpi", "--no-load-wait", "--model", "claude-opus-5-5",
                               "--", "--continue"])
        self.assertEqual(ctx.exception.code, "NON_ANTHROPIC_SESSION")
        self.assertIn(["tab", "close", "w0:t5"], calls)
        start_on_pane.assert_not_called()


class AgyKindTest(unittest.TestCase):
    """agy is a herdr kind: herdr starts it, and --model and other agy flags pass through unchanged."""

    AGY = {"name": "gem", "tab_id": "w0:t3", "pane_id": "w0:p3", "agent": "agy"}

    def setUp(self):
        # The agy block has its own tests below (AgyBlockTest); here it sees no client and no herdr sender.
        env = patch.dict(MOD.os.environ, {}, clear=True)
        scope = patch.object(MOD, "client_scope", return_value={"workspaces": set(), "paths": ["/nonexistent-client"]})
        spaces = patch.object(MOD, "workspaces", return_value=[{"workspace_id": "w0", "label": "scratch"}])
        spaces.start()
        self.addCleanup(spaces.stop)
        # Stale-name release and first-run handling have their own tests (test_first_run.py).
        # The shell-prompt check has its own tests (test_tiers.py ReplaceTest).
        for target, value in (("free_stale_name", None), ("agent_row", None), ("require_shell_prompt", None)):
            fake = patch.object(MOD, target, return_value=value)
            fake.start()
            self.addCleanup(fake.stop)
        env.start()
        scope.start()
        self.addCleanup(env.stop)
        self.addCleanup(scope.stop)

    def start(self, argv):
        calls = []
        with patch.object(MOD, "herdr", side_effect=lambda a, timeout=None: calls.append(list(a)) or {}), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p3", "cwd": "/tmp/ok"}), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_start(argv)
        return out, calls

    def test_start_agy_uses_herdr_agent_start_not_the_rpi_launcher(self):
        out, calls = self.start(["gem", "--tab", "w0:t3", "--kind", "agy"])
        self.assertEqual(calls, [["agent", "start", "gem", "--kind", "agy", "--pane", "w0:p3"]])
        self.assertEqual(out, {"tab_id": "w0:t3", "name": "gem", "kind": "agy"})
        self.assertNotIn("agy", MOD.PANE_SEND_KINDS)

    def test_model_flag_passes_through_to_agy(self):
        _, calls = self.start(["gem", "--tab", "w0:t3", "--kind", "agy", "--model", "gemini-3-pro"])
        self.assertEqual(calls, [["agent", "start", "gem", "--kind", "agy", "--pane", "w0:p3", "--", "--model", "gemini-3-pro"]])

    def test_other_agy_flags_pass_through_after_dashdash_in_order(self):
        _, calls = self.start(["gem", "--tab", "w0:t3", "--kind", "agy", "--model", "m1", "--", "--effort", "high", "--mode", "plan"])
        self.assertEqual(calls[0][-7:], ["--", "--model", "m1", "--effort", "high", "--mode", "plan"])

    def test_spawn_agy_starts_it_in_the_new_tab(self):
        calls = []

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["tab", "create"]:
                return {"tab": {"tab_id": "w0:t3", "label": "gem"}, "root_pane": {"pane_id": "w0:p3"}}
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "resolve_workspace", return_value={"workspace_id": "w0"}), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_spawn(["gem", "--workspace", "misc", "--kind", "agy", "--cwd", "/tmp/ok", "--model", "gemini-3-pro"])
        self.assertEqual(calls[-1], ["agent", "start", "gem", "--kind", "agy", "--pane", "w0:p3", "--", "--model", "gemini-3-pro"])
        self.assertEqual(out["kind"], "agy")

    def test_busy_pane_is_retried_for_agy(self):
        attempts = []

        def fake(args, timeout=None):
            attempts.append(list(args))
            if len(attempts) < 3:
                raise MOD.HerdrError("agent_pane_busy", "BUSY")
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD.time, "sleep", return_value=None):
            MOD.start_on_pane("gem", "agy", "w0:p3")
        self.assertEqual(len(attempts), 3)

    def test_send_to_agy_uses_agent_prompt_and_allows_wait(self):
        calls = []

        def fake(args, timeout=None):
            calls.append(list(args))
            return {"agents": [self.AGY]} if args[:2] == ["agent", "list"] else {}

        with patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            MOD.cmd_send(["gem", "--no-prefix", "--wait", "hi"])
        prompt = [c for c in calls if c[:2] == ["agent", "prompt"]]
        self.assertEqual(prompt, [["agent", "prompt", self.AGY["pane_id"], "hi", "--wait"]])

    def test_status_row_shows_agy_kind(self):
        row = MOD.public_tab(
            {"workspace_id": "w0", "tab_id": "w0:t3", "label": "gem", "agent_status": "idle"},
            {"pane_id": "w0:p3", "cwd": "/tmp", "agent": "agy"},
            {"name": "gem", "agent": "agy", "cwd": "/tmp"},
        )
        self.assertEqual(row["kind"], "agy")

    def test_unknown_kind_is_still_refused_with_json_error(self):
        refusal = subprocess.CompletedProcess([], 2, stdout="", stderr="error: invalid value 'nope' for '--kind <KIND>'")
        with patch.object(MOD.subprocess, "run", return_value=refusal) as run, \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p3"}), \
             patch.object(MOD, "require_shell_prompt"), \
             patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD.sys, "stdout", new_callable=io.StringIO) as out:
            code = MOD.main(["start", "x", "--tab", "w0:t3", "--kind", "nope"])
        self.assertEqual(code, 1)
        self.assertEqual(run.call_count, 1)  # a refusal is not retried
        body = json.loads(out.getvalue())
        self.assertFalse(body["ok"])
        self.assertIn("invalid value 'nope'", body["error"])

    def test_help_names_agy_and_its_rules(self):
        for text in ("agy = the way to use Google's top Gemini models", "Google AI Ultra subscription ($99 level",
                     "about 5x Pro quota", "prompts are kept, may train, human review",
                     "personal and\nGXB-internal work only", "Never route the\nsubscription through cliproxy"):
            self.assertIn(text, MOD.USAGE)

    def test_command_help_prints_usage_and_sends_nothing(self):
        # Dreamer Nov 25: `herdr-cli send --help` answered only "prompt text is empty" (32 hits)
        for argv in (["send", "--help"], ["send", "-h"], ["ask", "--help"], ["start", "-h"]):
            with self.subTest(argv=argv), patch.object(MOD, "herdr") as herdr, \
                    patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(MOD.main(argv), 0)
                herdr.assert_not_called()
                text = out.getvalue()
                self.assertTrue(text.startswith(f"  herdr-cli {argv[0]} <"), text[:80])
                self.assertIn("Usage:", text)
                self.assertNotIn("prompt text is empty", text)

    def test_help_later_in_the_args_is_prompt_text(self):
        with patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p1"}), \
                patch.object(MOD, "herdr", return_value={"sent": True}) as herdr, \
                patch.dict(os.environ, {"HERDR_TAB_ID": "", "HERDR_WORKSPACE_ID": ""}), \
                patch("sys.stdout", new_callable=io.StringIO):
            MOD.main(["send", "w0:t1", "--no-prefix", "--help"])
        self.assertTrue(herdr.called)
        self.assertIn("--help", herdr.call_args[0][0])


class AgyBlockTest(unittest.TestCase):
    """Security, Nov 24: no agy start in a client project, no send to an agy tab from a client manager's tab.
    Fake names only: this repo is public."""

    AGY = {"name": "gem", "tab_id": "w0:t3", "pane_id": "w0:p3", "agent": "agy"}
    PI = {"name": "lane", "tab_id": "w0:t4", "pane_id": "w0:p4", "agent": "pi"}
    SPACES = [{"workspace_id": "wM", "label": "misc"}, {"workspace_id": "wA", "label": "acme"},
              {"workspace_id": "wF", "label": "Family"}, {"workspace_id": "wT", "label": "tools"},
              {"workspace_id": "w0", "label": "scratch"}]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.projects = self.tmp / "projects"
        for name in ("acme", "acme-api", "family", "misc", "hq"):
            (self.projects / name).mkdir(parents=True)
        (self.projects / "acme" / "app" / "models").mkdir(parents=True)
        self.tools = self.tmp / "tools"
        (self.tools / "herdr-cli").mkdir(parents=True)
        self.link = self.tmp / "shortcut"
        self.link.symlink_to(self.projects / "acme")
        self.managers = self.tmp / "managers.yml"
        self.managers.write_text(
            "managers:\n"
            f"  admin:\n    workspace: misc\n    cwd: {self.projects}/misc\n"
            f"  hq:\n    workspace: hq\n    cwd: {self.projects}/hq\n"
            f"  acme:\n    client: true\n    workspace: acme\n    cwd: {self.projects}/acme\n    repos: [acme-api]\n"
            f"  family:\n    private: true\n    workspace: Family\n    cwd: {self.projects}/family\n"
        )
        self.env = {"HOME": str(self.tmp), "HERDR_CLI_MANAGERS": str(self.managers), "HERDR_CLI_PROJECTS": str(self.projects)}

    def run_cmd(self, fn, argv, env=None, cwd=None, agents=(), calls=None):
        calls = [] if calls is None else calls

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["agent", "list"]:
                return {"agents": list(agents)}
            if args[:2] == ["workspace", "list"]:
                return {"workspaces": self.SPACES}
            if args[:2] == ["pane", "list"]:
                return {"panes": [{"tab_id": "w0:t3", "pane_id": "w0:p3", "cwd": str(cwd)}] if cwd else []}
            if args[:2] == ["tab", "create"]:
                return {"tab": {"tab_id": "w0:t3", "label": "gem"}, "root_pane": {"pane_id": "w0:p3"}}
            return {}

        pane = {"pane_id": "w0:p3", "cwd": str(cwd) if cwd else None}
        with patch.dict(MOD.os.environ, self.env if env is None else env, clear=True), \
             patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "pane_for_tab", return_value=pane), \
             patch.object(MOD, "journal_send", return_value=None), \
             patch.object(MOD, "start_rpi_on_pane", return_value={}), \
             patch.object(MOD, "require_shell_prompt"), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            return fn(argv)

    def start_agy(self, cwd, **kw):
        return self.run_cmd(MOD.cmd_start, ["gem", "--tab", "w0:t3", "--kind", "agy"], cwd=cwd, **kw)

    def assertRefused(self, call, *args, **kw):
        with self.assertRaises(MOD.HerdrError) as caught:
            call(*args, **kw)
        self.assertEqual(caught.exception.code, "AGY_BLOCK")
        return str(caught.exception)

    # start / spawn

    def test_agy_start_in_client_project_refused_and_nothing_started(self):
        calls = []
        message = self.assertRefused(self.start_agy, self.projects / "acme", calls=calls)
        self.assertIn("client project", message)
        self.assertEqual([c for c in calls if c[0] == "agent" and c[1] == "start"], [])

    def test_agy_start_in_client_subfolder_refused(self):
        self.assertRefused(self.start_agy, self.projects / "acme" / "app" / "models")

    def test_agy_start_in_a_folder_that_does_not_exist_yet_under_a_client_refused(self):
        self.assertRefused(self.start_agy, self.projects / "acme" / "not-made-yet")

    def test_agy_start_through_a_symlink_to_a_client_refused(self):
        self.assertRefused(self.start_agy, self.link)
        self.assertRefused(self.start_agy, self.link / "app")

    def test_agy_start_through_a_symlink_inside_an_allowed_folder_refused(self):
        (self.tools / "herdr-cli" / "x").symlink_to(self.projects / "acme" / "app")
        self.assertRefused(self.start_agy, self.tools / "herdr-cli" / "x")

    def test_agy_start_in_a_client_repo_folder_refused(self):
        self.assertRefused(self.start_agy, self.projects / "acme-api")

    def test_agy_start_in_a_private_manager_folder_refused(self):
        self.assertRefused(self.start_agy, self.projects / "family")

    def test_agy_start_in_tools_and_hq_allowed(self):
        for folder in (self.tools / "herdr-cli", self.projects / "hq", self.projects / "misc"):
            calls = []
            out = self.start_agy(folder, calls=calls)
            self.assertEqual(out["kind"], "agy")
            self.assertEqual(len([c for c in calls if c[:2] == ["agent", "start"]]), 1)

    def test_a_folder_whose_name_only_starts_like_a_client_is_allowed(self):
        (self.projects / "acme-internal").mkdir()
        self.start_agy(self.projects / "acme-internal")

    def test_agy_start_with_unknown_pane_folder_refused(self):
        self.assertRefused(self.start_agy, None)

    def test_pi_and_rpi_start_in_a_client_project_unaffected(self):
        calls = []
        out = self.run_cmd(MOD.cmd_start, ["lane", "--tab", "w0:t3"], cwd=self.projects / "acme", calls=calls)
        self.assertEqual(out["kind"], "pi")
        self.assertEqual(len([c for c in calls if c[:2] == ["agent", "start"]]), 1)
        out = self.run_cmd(MOD.cmd_start, ["lane", "--tab", "w0:t3", "--kind", "rpi"], cwd=self.projects / "acme")
        self.assertEqual(out["kind"], "rpi")
        # and with the managers file missing: pi and rpi still start
        env = {"HOME": str(self.tmp), "HERDR_CLI_MANAGERS": str(self.tmp / "gone.yml")}
        self.assertEqual(self.run_cmd(MOD.cmd_start, ["lane", "--tab", "w0:t3"], env=env, cwd=self.projects / "acme")["kind"], "pi")

    def test_spawn_agy_with_cwd_in_a_client_project_refused_before_a_tab_is_made(self):
        calls = []
        argv = ["gem", "--workspace", "misc", "--kind", "agy", "--cwd", str(self.link / "app")]
        with patch.object(MOD, "resolve_workspace", return_value=self.SPACES[0]):
            self.assertRefused(self.run_cmd, MOD.cmd_spawn, argv, calls=calls)
        self.assertEqual([c for c in calls if c[:2] == ["tab", "create"]], [])

    def test_spawn_agy_with_cwd_outside_clients_allowed(self):
        calls = []
        argv = ["gem", "--workspace", "misc", "--kind", "agy", "--cwd", str(self.tools)]
        with patch.object(MOD, "resolve_workspace", return_value=self.SPACES[0]):
            out = self.run_cmd(MOD.cmd_spawn, argv, calls=calls)
        self.assertEqual(out["kind"], "agy")
        self.assertEqual(len([c for c in calls if c[:2] == ["agent", "start"]]), 1)

    def test_spawn_agy_without_cwd_uses_the_workspace_folder(self):
        argv = ["gem", "--workspace", "x", "--kind", "agy"]
        with patch.object(MOD, "resolve_workspace", return_value=self.SPACES[1]):  # client workspace
            self.assertRefused(self.run_cmd, MOD.cmd_spawn, argv, cwd=self.tools)
        with patch.object(MOD, "resolve_workspace", return_value=self.SPACES[3]):  # folder in a client project
            self.assertRefused(self.run_cmd, MOD.cmd_spawn, argv, cwd=self.projects / "acme" / "app")
            self.assertRefused(self.run_cmd, MOD.cmd_spawn, argv, cwd=None)  # folder unknown
            self.assertEqual(self.run_cmd(MOD.cmd_spawn, argv, cwd=self.tools)["kind"], "agy")

    def test_spawn_pi_in_a_client_workspace_unaffected(self):
        argv = ["lane", "--workspace", "x"]
        with patch.object(MOD, "resolve_workspace", return_value=self.SPACES[1]):
            self.assertEqual(self.run_cmd(MOD.cmd_spawn, argv, cwd=self.projects / "acme")["kind"], "pi")

    # managers file missing or unusable: fail closed

    def test_managers_file_missing_refuses_agy_start(self):
        env = {"HOME": str(self.tmp), "HERDR_CLI_MANAGERS": str(self.tmp / "gone.yml")}
        message = self.assertRefused(self.start_agy, self.tools, env=env)
        self.assertIn("gone.yml", message)

    def test_no_managers_file_set_refuses_agy_start(self):
        self.assertRefused(self.start_agy, self.tools, env={"HOME": str(self.tmp)})

    def test_setting_file_in_home_is_used(self):
        (self.tmp / ".config/herdr-cli").mkdir(parents=True)
        (self.tmp / ".config/herdr-cli/managers").write_text(str(self.managers) + "\n")
        env = {"HOME": str(self.tmp), "HERDR_CLI_PROJECTS": str(self.projects)}
        self.start_agy(self.tools, env=env)
        self.assertRefused(self.start_agy, self.projects / "acme", env=env)

    def test_broken_managers_file_refuses_agy_start(self):
        for text in ("managers: [unclosed\n", "nothing: here\n", "managers: 5\n", "", "managers:\n  a: 7\n"):
            self.managers.write_text(text)
            self.assertRefused(self.start_agy, self.tools)

    def test_managers_file_marking_no_client_refuses_agy_start(self):
        self.managers.write_text(f"managers:\n  admin:\n    workspace: misc\n    cwd: {self.projects}/misc\n")
        self.assertRefused(self.start_agy, self.tools)

    # send / ask

    def send_as(self, workspace_id, target="gem", agents=None, tab="w0:tZ", fn=None, calls=None, **kw):
        env = dict(self.env, HERDR_TAB_ID=tab, HERDR_WORKSPACE_ID=workspace_id)
        argv = [target, "--no-prefix", "hello"]
        return self.run_cmd(fn or MOD.cmd_send, argv, env=kw.pop("env", env), agents=agents or [self.AGY, self.PI], calls=calls)

    def test_send_to_agy_from_a_client_manager_tab_refused_and_nothing_sent(self):
        for target in ("gem", "w0:t3", "w0:p3"):
            calls = []
            message = self.assertRefused(self.send_as, "wA", target=target, calls=calls)
            self.assertIn("client workspace acme", message)
            self.assertEqual([c for c in calls if c[0] == "agent" and c[1] == "prompt"], [])

    def test_send_to_agy_from_a_private_manager_tab_refused(self):
        self.assertRefused(self.send_as, "wF")

    def test_send_to_agy_from_misc_and_hq_allowed(self):
        for workspace_id in ("wM", "wT"):
            calls = []
            self.send_as(workspace_id, calls=calls)
            self.assertEqual(len([c for c in calls if c[:3] == ["agent", "prompt", self.AGY["pane_id"]]]), 1)

    def test_send_to_a_non_agy_tab_from_a_client_manager_unaffected(self):
        calls = []
        self.send_as("wA", target="lane", calls=calls)
        self.assertEqual(len([c for c in calls if c[:3] == ["agent", "prompt", self.PI["pane_id"]]]), 1)

    def test_send_to_a_non_agy_tab_needs_no_managers_file(self):
        env = {"HOME": str(self.tmp), "HERDR_TAB_ID": "w0:tZ", "HERDR_WORKSPACE_ID": "wA"}
        self.send_as("wA", target="lane", env=env)

    def test_send_to_agy_from_outside_herdr_allowed(self):
        calls = []
        self.send_as("", env=dict(self.env), calls=calls)
        self.assertEqual(len([c for c in calls if c[:3] == ["agent", "prompt", self.AGY["pane_id"]]]), 1)

    def test_send_to_agy_with_managers_file_missing_refused_from_a_herdr_tab(self):
        env = {"HOME": str(self.tmp), "HERDR_CLI_MANAGERS": str(self.tmp / "gone.yml"),
               "HERDR_TAB_ID": "w0:tZ", "HERDR_WORKSPACE_ID": "wM"}
        self.assertRefused(self.send_as, "wM", env=env)

    def test_send_to_agy_from_an_unknown_workspace_refused(self):
        self.assertRefused(self.send_as, "wNOPE")

    def test_sender_workspace_comes_from_the_tab_id_when_the_workspace_variable_is_missing(self):
        env = dict(self.env, HERDR_TAB_ID="wA:t1")
        self.assertRefused(self.send_as, "", env=env)

    def test_ask_to_agy_from_a_client_manager_refused(self):
        self.assertRefused(self.send_as, "wA", fn=MOD.cmd_ask)

    # One pair opened by the owner (Christian, Dec 28, 2026)

    def open_pair(self, *lines, check="cat"):
        conf = self.tmp / ".config" / "herdr-cli"
        conf.mkdir(parents=True, exist_ok=True)
        (conf / "agy-open-pairs").write_text("\n".join(lines) + "\n")
        if check:
            program = self.tmp / "check"
            program.write_text("#!/bin/sh\n[ \"$1 $2\" = \"scrub --require-table\" ] || exit 9\n" + check + "\n")
            program.chmod(0o755)
            (conf / "secret-check").write_text(f"{program}\n")

    def setup_real(self, tab):
        """What herdr proves about the sender's own pane."""
        patcher = patch.object(MOD, "real_pane", return_value=tab and {"tab_id": tab})
        patcher.start()
        self.addCleanup(patcher.stop)

    def sent_as(self, tab, target="gem", **kw):
        calls = []
        self.send_as(tab.split(":")[0], tab=tab, target=target, calls=calls, **kw)
        return len([c for c in calls if c[:3] == ["agent", "prompt", self.AGY["pane_id"]]])

    def test_an_open_pair_may_send_and_ask(self):
        self.setup_real("wA:t1")
        self.open_pair("# a comment", "wA:t1 w0:t3   # opened by the owner")
        for target in ("gem", "w0:t3", "w0:p3"):
            self.assertEqual(self.sent_as("wA:t1", target=target), 1)
        calls = []
        self.send_as("wA", tab="wA:t1", fn=MOD.cmd_ask, calls=calls)
        self.assertEqual(len([c for c in calls if c[:2] == ["agent", "prompt"]]), 1)

    def test_an_open_pair_opens_no_other_tab_and_no_other_client(self):
        self.open_pair("wA:t1 w0:t3", "wA w0:t3", "wF:t9 w0:t4")
        for tab in ("wA:t2", "wA:t11", "wF:t1", "wF:t9"):
            self.assertRefused(self.send_as, tab.split(":")[0], tab=tab)
        self.setup_real("wA:t1")
        other = dict(self.AGY, name="gem2", tab_id="w0:t5", pane_id="w0:p5")
        self.assertRefused(self.send_as, "wA", tab="wA:t1", target="gem2", agents=[self.AGY, other])

    def test_an_open_pair_needs_the_real_tab(self):
        self.open_pair("wA:t1 w0:t3")
        for real in (None, "wA:t2", "wF:t1"):   # the environment says wA:t1, herdr does not
            self.setup_real(real)
            self.assertRefused(self.send_as, "wA", tab="wA:t1")

    def test_an_open_pair_sends_no_known_secret(self):
        self.setup_real("wA:t1")
        for check, word in (("sed s/hello/MARK/", "known secret value"), ("exit 5", "exit 5"), (None, "no secret check")):
            with self.subTest(check=check):
                conf = self.tmp / ".config" / "herdr-cli" / "secret-check"
                conf.unlink(missing_ok=True)
                self.open_pair("wA:t1 w0:t3", check=check)
                calls = []
                for fn in (MOD.cmd_send, MOD.cmd_ask):
                    self.assertIn(word, self.assertRefused(self.send_as, "wA", tab="wA:t1", fn=fn, calls=calls))
                self.assertEqual([c for c in calls if c[:2] == ["agent", "prompt"]], [])

    def test_ask_to_agy_from_misc_reaches_herdr(self):
        calls = []
        self.send_as("wM", fn=MOD.cmd_ask, calls=calls)
        self.assertEqual(len([c for c in calls if c[:2] == ["agent", "prompt"]]), 1)

    def test_refusal_is_a_json_error_with_exit_1(self):
        out = io.StringIO()
        with patch.dict(MOD.os.environ, dict(self.env), clear=True), \
             patch.object(MOD, "pane_for_tab", return_value={"pane_id": "w0:p3", "cwd": str(self.projects / "acme")}), \
             patch.object(MOD.sys, "stdout", out):
            code = MOD.main(["start", "gem", "--tab", "w0:t3", "--kind", "agy"])
        body = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual((body["ok"], body["code"]), (False, "AGY_BLOCK"))


class RpiSessionTest(unittest.TestCase):
    """rpi keeps sessions in <cwd>/.rpi unless told; start passes a per-name --session-dir and status reads it."""

    def test_start_adds_session_dir_per_name(self):
        calls = []
        tmp = tempfile.mkdtemp()

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["agent", "list"]:
                return {"agents": [{"pane_id": "w0:p1", "agent": "rpi"}]}
            return {}

        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD, "RPI_SESSIONS", tmp):
            MOD.start_rpi_on_pane("mgr-x", "w0:p1", extra=["--model", "cliproxy/claude-opus-5-5"])
        run = [c for c in calls if c[:2] == ["pane", "run"]][0][3]
        self.assertIn("--session-dir " + os.path.join(tmp, "mgr-x"), run)
        self.assertTrue(os.path.isdir(os.path.join(tmp, "mgr-x")))
        self.assertEqual(os.stat(os.path.join(tmp, "mgr-x")).st_mode & 0o777, 0o700)

    def test_status_session_for_rpi_reads_newest_file_and_epoch_ms(self):
        tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(tmp, "mgr-x", "--private-tmp--"))
        old = os.path.join(tmp, "mgr-x", "a.jsonl")
        new = os.path.join(tmp, "mgr-x", "--private-tmp--", "b.jsonl")
        open(old, "w").write("")
        line = json.dumps({"kind": "entry", "type": "message", "timestamp": 1794194871548,
                           "message": {"role": "assistant", "content": [{"type": "text", "text": "Ready?"}],
                                       "usage": {"totalTokens": 3142}}}, separators=(",", ":"))
        open(new, "w").write(line + "\n")
        os.utime(old, (1, 1))
        with patch.object(MOD, "RPI_SESSIONS", tmp):
            path = MOD.agent_session_path({"agent": "rpi", "name": "mgr-x"})
            self.assertEqual(path, new)
            self.assertIsNone(MOD.agent_session_path({"agent": "rpi", "name": "other"}))
            self.assertEqual(MOD.agent_session_path({"agent": "pi", "name": "mgr-x", "agent_session": {"value": "/p"}}), "/p")
        facts = MOD.session_facts(path)
        self.assertEqual(facts["context_tokens"], 3142)
        self.assertTrue(facts["ends_with_question"])
        self.assertTrue(facts["last_assistant_at"].startswith("2026-11-09T03:27:51"))


class BlockedStatusTest(unittest.TestCase):
    """Tasks 88cb39cc: a lane whose newest assistant message is a usage-limit error is blocked, not idle."""

    def facts(self, messages):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "s.jsonl")
            with open(path, "w") as handle:
                for index, (role, text, extra) in enumerate(messages):
                    message = {"role": role, "content": [{"type": "text", "text": text}], **extra}
                    handle.write(json.dumps({"type": "message", "timestamp": 1794194871548 + index, "message": message}, separators=(",", ":")) + "\n")
            return MOD.session_facts(path)

    def test_limit_error_on_the_first_turn_is_blocked(self):
        facts = self.facts([("user", "Read BRIEF", {}),
                            ("assistant", "", {"stopReason": "error", "errorMessage": "429 usage limit reached, retry in 7h"})])
        self.assertTrue(facts["blocked"])
        self.assertIn("usage limit", facts["blocked_reason"])

    def test_later_good_answer_clears_it_and_other_errors_do_not_count(self):
        error = ("assistant", "", {"stopReason": "error", "errorMessage": "rate limit"})
        self.assertFalse(self.facts([error, ("assistant", "Done.", {"stopReason": "stop"})])["blocked"])
        other = ("assistant", "", {"stopReason": "error", "errorMessage": "invalid request"})
        self.assertFalse(self.facts([("user", "hi", {}), other])["blocked"])
        self.assertFalse(self.facts([("user", "hi", {}), ("assistant", "ok", {})])["blocked"])

    def test_status_shows_blocked_instead_of_the_herdr_state(self):
        facts = {"idle_hours": 1.0, "ends_with_question": False, "last_user_at": None, "last_assistant_at": None,
                 "context_tokens": None, "last_assistant_tail": None, "blocked": True, "blocked_reason": "usage limit error: 429"}
        agent = {"tab_id": "w0:t1", "workspace_id": "w0", "name": "lane", "agent_status": "idle", "cwd": "/x", "agent": "rpi"}
        with patch.object(MOD, "workspaces", return_value=[{"workspace_id": "w0", "label": "misc"}]), \
             patch.object(MOD, "herdr", return_value={"tabs": [{"tab_id": "w0:t1", "label": "lane"}]}), \
             patch.object(MOD, "agents", return_value=[agent]), \
             patch.object(MOD, "agent_session_path", return_value="/s"), \
             patch.object(MOD, "session_facts", return_value=facts), \
             patch.object(MOD, "emit_ok", side_effect=lambda data: data):
            out = MOD.cmd_status([])
        row = out["tabs"][0]
        self.assertEqual((row["status"], row["herdr_status"], row["blocked"]), ("blocked", "idle", True))


class AtFileTest(unittest.TestCase):
    """pc_ed86bd5c: @FILE is not read; if the sole text arg names a readable file after @, refuse with 'use --file PATH'."""

    def test_send_at_readable_file_refused_with_use_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "msg.md"
            path.write_text("secret body\n")
            with patch.object(MOD, "herdr") as herdr, \
                 patch.object(MOD, "journal_send") as journal, \
                 patch.object(MOD, "use_real_place"), \
                 patch.object(MOD.sys, "stdout", new_callable=io.StringIO) as out:
                code = MOD.main(["send", "w0:t1", "--no-prefix", f"@{path}"])
            self.assertEqual(code, 1)
            body = json.loads(out.getvalue())
            self.assertFalse(body["ok"])
            self.assertEqual(body["code"], "USAGE")
            self.assertIn(f"use --file {path}", body["error"])
            herdr.assert_not_called()
            journal.assert_not_called()

    def test_ask_at_readable_file_refused_too(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "q.md"
            path.write_text("question\n")
            with patch.object(MOD, "herdr") as herdr:
                with self.assertRaises(MOD.HerdrError) as caught:
                    MOD.cmd_ask(["w0:t1", "--no-prefix", f"@{path}"])
            self.assertEqual(caught.exception.code, "USAGE")
            self.assertIn(f"use --file {path}", str(caught.exception))
            herdr.assert_not_called()

    def test_send_at_tilde_file_refused_with_use_file(self):
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "note.md").write_text("hi\n")
            with patch.dict(MOD.os.environ, {"HOME": home}), patch.object(MOD, "herdr") as herdr:
                with self.assertRaises(MOD.HerdrError) as caught:
                    MOD.cmd_send(["w0:t1", "--no-prefix", "@~/note.md"])
            self.assertEqual(caught.exception.code, "USAGE")
            self.assertIn("use --file ~/note.md", str(caught.exception))
            herdr.assert_not_called()

    def test_non_file_at_mentions_and_multi_word_messages_send_literally(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "msg.md"
            path.write_text("body\n")
            cases = [
                ("@alice", "@alice"),
                ("@", "@"),
                (f"@{folder}", f"@{folder}"),  # directory, not a readable file
                (f"@{path}.missing", f"@{path}.missing"),
            ]
            bot = {"name": "bot", "agent": "pi", "pane_id": "w0:p1", "tab_id": "w0:t1"}
            for arg, expected in cases:
                with self.subTest(arg=arg), \
                     patch.object(MOD, "resolve_send_target", return_value=bot), \
                     patch.object(MOD, "journal_send"), \
                     patch.object(MOD, "emit_ok", side_effect=lambda d: d), \
                     patch.object(MOD, "herdr", return_value={"sent": True}) as herdr:
                    MOD.cmd_send(["bot", "--no-prefix"] + (["--allow-short"] if len(arg) < 2 else []) + [arg])
                    self.assertEqual(herdr.call_args.args[0][3], expected)
            # A 1-character text is refused without --allow-short (stray 'x' sends, Nov 29).
            for short in ("x", " y "):
                with self.subTest(short=short), patch.object(MOD, "herdr") as herdr:
                    with self.assertRaises(MOD.HerdrError):
                        MOD.cmd_send(["bot", "--no-prefix", short])
                    herdr.assert_not_called()
            with patch.object(MOD, "resolve_send_target", return_value=bot), \
                 patch.object(MOD, "journal_send"), \
                 patch.object(MOD, "emit_ok", side_effect=lambda d: d), \
                 patch.object(MOD, "herdr", return_value={"sent": True}) as herdr:
                MOD.cmd_send(["bot", "--no-prefix", f"@{path}", "please", "read"])
                self.assertEqual(herdr.call_args.args[0][3], f"@{path} please read")


class ReplaceNameTakenTest(unittest.TestCase):
    """start --replace: the name is still held for the SAME pane after the agent exited (Dec 7). Release it, retry ONCE.
    Fakes only: no real herdr."""

    PANE = "w0:p5"
    NAME = "lane"
    SHELL_ONLY = {"pane_id": "w0:p5", "shell_pid": 100, "foreground_process_group_id": 100,
                  "foreground_processes": [{"pid": 100, "name": "zsh"}]}

    @staticmethod
    def taken(name, *panes):
        cands = "; ".join(f"terminal_id=term_{p} pane_id={p} workspace_id=w0 tab_id=w0:t5 cwd=/x status=Done" for p in panes)
        failure = MOD.HerdrError(f"agent name {name} is already used; candidates: {cands}", "HERDR")
        failure.herdr_code = "agent_name_taken"
        return failure

    def run_start(self, start_results, rows=None, replace=True, process_info=None, release_fails=False, kind="pi"):
        """start_results: what each `agent start` does in turn: an exception to raise, or a dict to return."""
        calls = []
        results = list(start_results)

        def fake(args, timeout=None):
            calls.append(list(args))
            if args[:2] == ["agent", "start"]:
                result = results.pop(0) if results else {}
                if isinstance(result, Exception):
                    raise result
                return result
            if args[:2] == ["agent", "list"]:
                return {"agents": rows if rows is not None else []}
            if args[:2] == ["pane", "list"]:  # every holder pane exists (a gone pane is freed by the older free_stale_name)
                return {"panes": [{"pane_id": self.PANE}, {"pane_id": "w9:p4"}]}
            if args[:2] == ["pane", "process-info"]:
                return {"process_info": process_info or self.SHELL_ONLY}
            if args[:2] == ["pane", "release-agent"] and release_fails:
                raise MOD.HerdrError("release boom", "HERDR")
            return {}

        error = None
        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD.time, "sleep", return_value=None):
            try:
                MOD.start_on_pane(self.NAME, kind, self.PANE, replace=replace)
            except MOD.HerdrError as caught:
                error = caught
        starts = [c for c in calls if c[:2] == ["agent", "start"]]
        releases = [c for c in calls if c[:2] == ["pane", "release-agent"]]
        return error, starts, releases

    def test_same_pane_holder_releases_then_one_retry_works(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE), {"ok": True}],
                                                 rows=[{"name": self.NAME, "pane_id": self.PANE, "agent": "pi"}])
        self.assertIsNone(error)
        self.assertEqual(len(starts), 2)
        self.assertEqual(releases, [["pane", "release-agent", self.PANE, "--source", "herdr-cli", "--agent", "pi"]])

    def test_same_pane_holder_and_the_retry_fails_stops_with_no_second_retry(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE), self.taken(self.NAME, self.PANE)])
        self.assertEqual(len(starts), 2)
        self.assertEqual(len(releases), 1)
        self.assertEqual(error.code, "START_FAILED")
        self.assertIn("No second retry", str(error))

    def test_different_pane_holder_is_not_released(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, "w9:p4")])
        self.assertEqual((len(starts), releases), (1, []))
        self.assertIn("already used", str(error))

    def test_own_pane_and_another_pane_both_holding_is_not_released(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE, "w9:p4")])
        self.assertEqual((len(starts), releases), (1, []))
        self.assertIn("already used", str(error))

    def test_agent_list_showing_the_name_on_another_pane_is_not_released(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE)],
                                                 rows=[{"name": self.NAME, "pane_id": "w9:p4", "agent": "pi"}])
        self.assertEqual((len(starts), releases), (1, []))
        self.assertIsNotNone(error)

    def test_holder_not_named_in_the_error_is_not_released(self):
        unknown = MOD.HerdrError("agent name lane is already used", "HERDR")
        unknown.herdr_code = "agent_name_taken"
        error, starts, releases = self.run_start([unknown])
        self.assertEqual((len(starts), releases), (1, []))

    def test_without_replace_nothing_is_released(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE)], replace=False)
        self.assertEqual((len(starts), releases), (1, []))
        self.assertIn("already used", str(error))

    def test_other_error_kind_is_not_released(self):
        other = MOD.HerdrError("boom", "HERDR")
        other.herdr_code = "something_else"
        error, starts, releases = self.run_start([other])
        self.assertEqual((len(starts), releases), (1, []))

    def test_pane_no_longer_at_a_shell_is_not_released(self):
        busy = dict(self.SHELL_ONLY, foreground_process_group_id=200,
                    foreground_processes=[{"pid": 200, "name": "pi"}])
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE)], process_info=busy)
        self.assertEqual((len(starts), releases), (1, []))

    def test_release_that_fails_stops_with_a_clear_error_and_no_retry(self):
        error, starts, releases = self.run_start([self.taken(self.NAME, self.PANE)], release_fails=True)
        self.assertEqual((len(starts), len(releases)), (1, 1))
        self.assertEqual(error.code, "NAME_RELEASE_FAILED")
        self.assertIn("No retry", str(error))

    def test_herdr_error_code_is_kept_from_the_json_error(self):
        body = json.dumps({"error": {"code": "agent_name_taken", "message": "agent name x is already used; pane_id=w0:p5"}})
        done = subprocess.CompletedProcess([], 1, stdout="", stderr=body)
        with patch.object(MOD.subprocess, "run", return_value=done):
            with self.assertRaises(MOD.HerdrError) as caught:
                MOD.herdr(["agent", "start", "x"])
        self.assertEqual(caught.exception.herdr_code, "agent_name_taken")
        self.assertEqual(MOD.name_holders(caught.exception), ["w0:p5"])

    def test_start_passes_replace_to_the_start_path(self):
        seen = []
        pane = {"pane_id": self.PANE, "cwd": "/tmp"}
        for argv, expected in ((["x", "--tab", "w0:t5", "--replace"], True), (["x", "--tab", "w0:t5"], False)):
            with patch.object(MOD, "pane_for_tab", return_value=pane), \
                 patch.object(MOD, "pick_and_guard", return_value=("pi", [], None)), \
                 patch.object(MOD, "stop_pane_agent", return_value=None), \
                 patch.object(MOD, "refuse_busy_pane", return_value=None), \
                 patch.object(MOD, "require_shell_prompt"), \
                 patch.object(MOD, "start_on_pane", side_effect=lambda *a, **k: seen.append(k.get("replace"))), \
                 patch.object(MOD, "emit_ok", return_value=0), \
                 patch.dict(MOD.os.environ, {}, clear=True):
                MOD.cmd_start(argv)
        self.assertEqual(seen, [True, False])


class SendToShellTest(unittest.TestCase):
    """send refuses a pane that runs only a shell (Dec 7: a brief was typed into a bare zsh). Fakes only."""

    ROW = {"name": "lane", "tab_id": "w0:t5", "pane_id": "w0:p5", "agent": "rpi"}  # the agent row stays after the process exits
    SHELL_ONLY = {"pane_id": "w0:p5", "shell_pid": 100, "foreground_process_group_id": 100,
                  "foreground_processes": [{"pid": 100, "name": "zsh"}]}

    def send(self, args, info, row=None, info_error=False):
        calls = []

        def fake(argv, timeout=None):
            calls.append(list(argv))
            if argv[:2] == ["agent", "list"]:
                return {"agents": [row or self.ROW]}
            if argv[:2] == ["pane", "process-info"]:
                if info_error:
                    raise MOD.HerdrError("no process info", "HERDR")
                return {"process_info": info}
            if argv[:2] == ["agent", "read"]:
                return {"raw": "x\n" + "\u2500" * 40 + "\n\n" + "\u2500" * 40 + "\n"}
            return {}

        error = None
        with patch.object(MOD, "herdr", side_effect=fake), patch.object(MOD.time, "sleep", return_value=None), \
             patch.object(MOD, "journal_send", return_value=None), patch.object(MOD, "emit_ok", side_effect=lambda d: d), \
             patch.dict(MOD.os.environ, {}, clear=True):
            try:
                MOD.cmd_send(args)
            except MOD.HerdrError as caught:
                error = caught
        typed = [c for c in calls if c[:2] in (["pane", "send-text"], ["pane", "send-keys"], ["agent", "prompt"])]
        return error, typed

    def test_shell_only_pane_is_refused_and_nothing_is_typed(self):
        error, typed = self.send(["w0:t5", "--no-prefix", "the whole brief"], self.SHELL_ONLY)
        self.assertEqual(error.code, "SEND_TO_SHELL")
        self.assertEqual(typed, [])
        self.assertNotIn("\n", str(error))
        self.assertIn("--allow-shell", str(error))

    def test_shell_only_pane_of_a_pi_row_is_refused_too(self):
        error, typed = self.send(["w0:t5", "--no-prefix", "the whole brief"], self.SHELL_ONLY, row=dict(self.ROW, agent="pi"))
        self.assertEqual((error.code, typed), ("SEND_TO_SHELL", []))

    def test_allow_shell_types_into_the_shell(self):
        error, typed = self.send(["w0:t5", "--no-prefix", "--allow-shell", "ls"], self.SHELL_ONLY)
        self.assertIsNone(error)
        self.assertEqual(typed[0], ["pane", "send-text", "w0:p5", "ls"])

    def test_agent_pane_is_unchanged(self):
        error, typed = self.send(["w0:t5", "--no-prefix", "hello"], AGENT_RUNNING, row=dict(self.ROW, agent="pi"))
        self.assertIsNone(error)
        self.assertEqual(typed, [["agent", "prompt", "w0:p5", "hello"]])

    def test_agent_started_through_a_launcher_shell_is_not_a_bare_shell(self):
        # the launcher is a bash process in its own foreground group, not the pane's shell
        info = {"shell_pid": 100, "foreground_process_group_id": 300,
                "foreground_processes": [{"pid": 301, "name": "rpi"}, {"pid": 300, "name": "bash"}]}
        error, typed = self.send(["w0:t5", "--no-prefix", "hello"], info)
        self.assertIsNone(error)
        self.assertEqual(typed[0][:3], ["pane", "send-text", "w0:p5"])

    def test_unreadable_process_info_does_not_block_the_send(self):
        error, typed = self.send(["w0:t5", "--no-prefix", "hello"], None, info_error=True)
        self.assertIsNone(error)
        self.assertTrue(typed)

    def test_help_names_allow_shell(self):
        self.assertIn("--allow-shell", MOD.USAGE)


class CommitCheckTest(unittest.TestCase):
    """send looks up commit-like ids after a commit word and logs one line per hit. Log only. Fakes only: git is a fake."""

    ROW = {"name": "lane", "tab_id": "w0:t5", "pane_id": "w0:p5", "agent": "pi"}
    SHA = "abc1234d"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "state" / "commit-check.log"
        self.roots = Path(self.tmp.name) / "roots"
        for name in ("alpha", "beta", "zeta-app"):
            (self.roots / name / ".git").mkdir(parents=True)
        (self.roots / "plain-folder").mkdir()   # no .git: not a repo
        self.alpha, self.beta, self.zeta = (str(self.roots / n) for n in ("alpha", "beta", "zeta-app"))
        self.env = {"HERDR_CLI_COMMIT_LOG": str(self.log), "HERDR_TAB_ID": "w0:t9",
                    "HERDR_CLI_COMMIT_ROOTS": str(self.roots)}

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, repo="/work/myrepo", known=(), toplevel_code=0, raises=None, other=None, fetch_adds=None):
        """A fake run_git. rev-parse answers the sender repo path. `cat-file --batch-check` in a repo answers from that
        repo's ids: `known` for the sender repo, `other` {path: ids} for the rest. `fetch` adds `fetch_adds` {path: ids}."""
        self.git_calls = []
        other = {k: set(v) for k, v in (other or {}).items()}
        for path, ids in other.items():
            for value in ids:
                self.put(path, value)
        self.fetch_ids = fetch_adds or {}
        # a fetched id lands in the object store like a real fetch would
        self.put_on_fetch = lambda path: [self.put(path, v) for v in self.fetch_ids.get(path, ())]

        def fake(args, timeout, cwd=None, input=None):
            self.git_calls.append((list(args), cwd))
            if raises:
                raise raises
            if args[0] == "rev-parse":
                return (toplevel_code, repo + "\n" if toplevel_code == 0 else "fatal: not a git repository\n")
            if args[0] == "fetch":
                for path, ids in (fetch_adds or {}).items():
                    if path == cwd:
                        other.setdefault(path, set()).update(ids)
                        self.put_on_fetch(path)
                return 0, ""
            ids = set(known) if cwd in (None, repo) else other.get(cwd, set())
            out = []
            for line in input.splitlines():
                value = line.split("^")[0]
                out.append("a" * 40 + " commit 230" if value in ids else f"{line} missing")   # git shows the full id when found
            return 0, "\n".join(out) + "\n"

        return fake

    def put(self, repo_path, value):
        """A loose object file named like an object id that starts with `value`."""
        folder = Path(repo_path) / ".git" / "objects" / value[:2]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (value[2:] + "0" * (38 - len(value[2:])))).write_text("x")

    def lookups(self):
        return [c for c in self.git_calls if c[0][0] == "cat-file"]

    def send(self, text, run_git=None, extra=(), patches=()):
        sent = []

        def fake(argv, timeout=None):
            if argv[:2] == ["agent", "list"]:
                return {"agents": [self.ROW]}
            if argv[:2] == ["pane", "process-info"]:
                return {"process_info": AGENT_RUNNING}
            if argv[:2] == ["agent", "prompt"]:
                sent.append(argv[3])
            return {}

        with patch.dict(MOD.os.environ, self.env, clear=True), patch.object(MOD, "herdr", side_effect=fake), \
             patch.object(MOD, "journal_send", return_value=None), patch.object(MOD, "emit_ok", side_effect=lambda d: 0), \
             patch.object(MOD, "run_git", side_effect=run_git or self.git()):
            for extra_patch in patches:
                extra_patch.start()
            try:
                code = MOD.cmd_send(["w0:t5", "--no-prefix", *extra, text])
            finally:
                patch.stopall()
        return code, sent

    def lines(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    # what counts as a hit

    def test_hits_only_after_a_commit_word(self):
        for text, expected in (
            ("commit abc1234d is live", ["abc1234d"]),
            ("Merged: ABC1234D", ["ABC1234D"]),
            ("PR 12 merged abc1234d", ["abc1234d"]),
            ("LIVE abc1234d", ["abc1234d"]),
            ("deployed `abc1234d`", ["abc1234d"]),
            ("main (abc1234d)", ["abc1234d"]),
            ("head abc1234d and sha 1a2b3c4d5e", ["abc1234d", "1a2b3c4d5e"]),
            ("sha=abc1234d", ["abc1234d"]),
            ("merged at abc1234d", ["abc1234d"]),
            ("commit sha abc1234d", ["abc1234d"]),
            ("key abc1234d wake abc1234d run 0a1b2c3d", []),            # no commit word
            ("the commit message I said abc1234d", []),                   # more than two words between
            ("commit abc123", []),                                        # 6 characters
            ("commit " + "a1" * 21, []),                                  # 42 characters
            ("commit 1234567", []),                                       # digits only: a number
            ("ahead abc1234d domain abc1234d", []),                       # the word must stand alone
            ("sha256 " + "ab12" * 16, []),
            ("commit abc1234d, merged abc1234d", ["abc1234d"]),           # the same id once
        ):
            with self.subTest(text=text):
                self.assertEqual(MOD.commit_hits(text), expected)

    # send

    def test_hit_after_commit_is_found_and_logged(self):
        code, sent = self.send(f"commit {self.SHA} is on main", self.git(known=(self.SHA,)))
        self.assertEqual(code, 0)
        row = self.lines()
        self.assertEqual(len(row), 1)
        self.assertEqual((row[0]["result"], row[0]["length"], row[0]["repo"], row[0]["sender"]),
                         ("found", 8, "myrepo", "w0:t9"))
        self.assertEqual((row[0]["found_in"], row[0]["step"]), ("myrepo", "sender"))
        self.assertIn("rev-parse", self.git_calls[0][0])
        self.assertEqual(self.git_calls[1][0], ["cat-file", "--batch-check"])
        self.assertEqual(len(self.lookups()), 1)   # found in the sender repo: no other repo is read

    def test_hit_after_merged_not_found_is_logged_and_the_message_is_unchanged(self):
        text = f"PR 41 merged {self.SHA}"
        code, sent = self.send(text, self.git(known=()))
        self.assertEqual((code, sent), (0, [text]))
        self.assertEqual([r["result"] for r in self.lines()], ["not_found"])

    def test_hex_without_a_commit_word_is_ignored(self):
        code, sent = self.send(f"key {self.SHA} wake {self.SHA}")
        self.assertEqual(code, 0)
        self.assertEqual((self.lines(), self.git_calls), ([], []))

    def test_no_sender_repo_still_searches_every_repo(self):
        code, sent = self.send(f"commit {self.SHA}", self.git(toplevel_code=128, other={self.beta: {self.SHA}}))
        self.assertEqual(code, 0)
        row = self.lines()
        self.assertEqual((row[0]["result"], row[0]["repo"], row[0]["found_in"], row[0]["step"]),
                         ("found", "none", "beta", "all"))
        self.assertEqual([c[1] for c in self.lookups()], [self.beta])   # only the repo whose store holds the prefix

    def test_a_commit_in_another_repo_is_found_by_the_all_repos_step(self):
        self.send(f"commit {self.SHA}", self.git(other={self.zeta: {self.SHA}}))
        row = self.lines()[0]
        self.assertEqual((row["result"], row["found_in"], row["step"]), ("found", "zeta-app", "all"))

    def test_a_repo_named_in_the_message_is_searched_before_the_rest(self):
        self.send(f"zeta-app merged {self.SHA}", self.git(other={self.zeta: {self.SHA}, self.alpha: {self.SHA}}))
        row = self.lines()[0]
        self.assertEqual((row["found_in"], row["step"]), ("zeta-app", "named"))
        self.assertEqual([c[1] for c in self.lookups()], ["/work/myrepo", self.zeta])   # found: the rest is not read

    def test_all_repos_step_first_repo_by_name_wins(self):
        self.send(f"commit {self.SHA}", self.git(other={self.zeta: {self.SHA}, self.beta: {self.SHA}}))
        self.assertEqual(self.lines()[0]["found_in"], "beta")

    def test_owner_slash_repo_names_a_repo(self):
        repos = [("zeta-app", "/p"), ("alpha", "/q"), ("hq", "/r")]
        self.assertEqual(MOD.named_repos("gxbvc/Zeta-App.git commit x, alpha-two, alpha", repos), ["zeta-app", "alpha"])
        self.assertEqual(MOD.named_repos("hq is two letters", repos), [])

    def test_not_found_anywhere_fetches_each_named_repo_once_and_looks_again(self):
        text = f"zeta-app commit {self.SHA}"
        self.send(text, self.git(fetch_adds={self.zeta: {self.SHA}}))
        row = self.lines()[0]
        self.assertEqual((row["result"], row["found_in"], row["step"]), ("found", "zeta-app", "fetched"))
        self.assertEqual([c for c in self.git_calls if c[0][0] == "fetch"][0][1], self.zeta)
        # a second send inside the gap does not fetch again
        self.send(text, self.git(fetch_adds={self.zeta: {self.SHA}}))
        self.assertEqual([c for c in self.git_calls if c[0][0] == "fetch"], [])
        self.assertEqual(self.lines()[1]["result"], "not_found")

    def test_no_fetch_when_the_message_names_no_repo(self):
        self.send(f"commit {self.SHA}", self.git())
        self.assertEqual([c for c in self.git_calls if c[0][0] == "fetch"], [])
        self.assertEqual(self.lines()[0]["result"], "not_found")

    def test_no_fetch_when_the_commit_was_found(self):
        self.send(f"zeta-app commit {self.SHA}", self.git(other={self.zeta: {self.SHA}}))
        self.assertEqual([c for c in self.git_calls if c[0][0] == "fetch"], [])

    def test_an_ambiguous_short_id_is_not_checked_and_never_fetched(self):
        def fake(args, timeout, cwd=None, input=None):
            if args[0] == "rev-parse":
                return 0, "/work/myrepo\n"
            self.git_calls.append((list(args), cwd))
            return 0, "".join(f"{l} ambiguous\n" if cwd == "/work/myrepo" else f"{l} missing\n" for l in input.splitlines())
        self.git_calls = []
        self.send(f"zeta-app commit {self.SHA}", fake)
        self.assertEqual(self.lines()[0]["result"], "not_checked")
        self.assertEqual([c for c in self.git_calls if c[0][0] == "fetch"], [])

    def test_one_lookup_per_repo_for_all_hits(self):
        self.send("commit abc1234d, merged bcd2345e", self.git(known=("abc1234d",), other={self.beta: {"bcd2345e"}}))
        rows = self.lines()
        self.assertEqual([(r["result"], r["found_in"]) for r in rows], [("found", "myrepo"), ("found", "beta")])
        self.assertEqual([c[1] for c in self.lookups()], ["/work/myrepo", self.beta])   # alpha holds neither id: not run

    def test_prefix_scan_reads_loose_objects_and_real_pack_index_files(self):
        repo = Path(self.tmp.name) / "real"
        repo.mkdir()
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "one"], ["commit", "-q", "--allow-empty", "-m", "two"]):
            subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)
        shas = subprocess.run(["git", "rev-list", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.split()
        dirs = MOD.object_dirs(str(repo))
        for sha in shas:   # loose
            for length in (7, 8, 13, 40):
                self.assertTrue(MOD.prefix_in_objects(dirs, sha[:length]), (sha, length))
        self.assertFalse(MOD.prefix_in_objects(dirs, "0" * 7))
        subprocess.run(["git", "gc", "-q"], cwd=repo, env=env, check=True)   # packed
        self.assertEqual(list((repo / ".git" / "objects").glob("??/*")), [])
        for sha in shas:
            for length in (7, 9, 40):
                self.assertTrue(MOD.prefix_in_objects(dirs, sha[:length]), (sha, length))
        self.assertFalse(MOD.prefix_in_objects(dirs, "0" * 7))
        self.assertFalse(MOD.prefix_in_objects(dirs, shas[0][:6] + "z".replace("z", "0" if shas[0][6] != "0" else "1")))
        # a linked worktree reads the main repo's objects
        subprocess.run(["git", "worktree", "add", "-q", str(Path(self.tmp.name) / "wt"), "-b", "x"], cwd=repo, env=env, check=True)
        self.assertTrue(MOD.prefix_in_objects(MOD.object_dirs(str(Path(self.tmp.name) / "wt")), shas[0][:8]))

    def test_not_a_repo_folder_is_not_searched(self):
        self.assertEqual([n for n, _ in MOD.git_repos() if n == "plain-folder"], [])
        with patch.dict(MOD.os.environ, self.env, clear=True):
            self.assertEqual([n for n, _ in MOD.git_repos()], ["alpha", "beta", "zeta-app"])

    def test_timeout_is_not_checked_and_the_send_still_goes(self):
        text = f"commit {self.SHA}"
        good = self.git(known=())

        def slow(args, timeout, cwd=None, input=None):   # the sender repo answers rev-parse, then its lookup times out
            if args[0] == "cat-file":
                raise subprocess.TimeoutExpired("git", 0.5)
            return good(args, timeout, cwd, input)
        code, sent = self.send(text, slow)
        self.assertEqual((code, sent), (0, [text]))
        self.assertEqual([r["result"] for r in self.lines()], ["not_checked"])
        # git missing altogether: the object stores are still read, and no repo holds the id
        code, sent = self.send(text, self.git(raises=subprocess.TimeoutExpired("git", 0.5)))
        self.assertEqual((code, sent), (0, [text]))
        self.assertEqual([r["result"] for r in self.lines()][1:], ["not_found"])

    def test_the_budget_is_for_all_repos_together(self):
        with patch.dict(MOD.os.environ, self.env, clear=True):
            with patch.object(MOD, "run_git", side_effect=self.git(known=("abc1234d",))), \
                 patch.object(MOD, "COMMIT_CHECK_BUDGET_S", 0):
                self.assertEqual(MOD.check_commits(["abc1234d", "bcd2345e"]),
                                 [("not_checked", "myrepo", None, None)] * 2)
            # clock: deadline 2.0; the sender repo answers at 0.2, the next repo starts too late
            ticks = iter([0.0, 0.1, 0.2, 0.3, 2.5, 2.6, 2.7, 2.8, 2.9, 3.0])
            with patch.object(MOD, "run_git", side_effect=self.git(known=("abc1234d",))), \
                 patch.object(MOD.time, "monotonic", side_effect=lambda: next(ticks, 9.0)):
                got = MOD.check_commits(["abc1234d", "bcd2345e"])
        self.assertEqual(got[0], ("found", "myrepo", "myrepo", "sender"))
        self.assertEqual(got[1][0], "not_checked")   # a miss in some repos, the rest unread: not proof

    def test_an_exception_in_the_check_does_not_stop_the_send(self):
        text = f"commit {self.SHA}"
        for broken in (patch.object(MOD, "check_commits", side_effect=RuntimeError("boom")),
                       patch.object(MOD, "commit_hits", side_effect=RuntimeError("boom")),
                       patch.object(MOD, "commit_log_path", side_effect=RuntimeError("boom")),
                       patch.object(MOD, "sender_id", side_effect=RuntimeError("boom"))):
            with self.subTest(broken=broken.attribute):
                code, sent = self.send(text, self.git(known=(self.SHA,)), patches=(broken,))
                self.assertEqual((code, sent), (0, [text]))

    def test_unwritable_log_does_not_stop_the_send(self):
        blocker = Path(self.tmp.name) / "file"
        blocker.write_text("x")
        self.env["HERDR_CLI_COMMIT_LOG"] = str(blocker / "sub" / "log")
        text = f"commit {self.SHA}"
        code, sent = self.send(text, self.git(known=(self.SHA,)))
        self.assertEqual((code, sent), (0, [text]))

    def test_message_sent_to_herdr_is_byte_for_byte_the_same_as_without_the_check(self):
        text = f"Line one\nmerged {self.SHA} and commit deadbeef12\n\u00e9 tail  "
        _, with_check = self.send(text, self.git(known=(self.SHA,)))
        with patch.object(MOD, "commit_check"):
            _, without = self.send(text)
        self.assertEqual(with_check, without)
        self.assertEqual(with_check, [text])
        self.assertEqual(len(self.lines()), 2)

    def test_the_log_holds_no_message_text_and_no_hex_string(self):
        text = f"PRIVATE-WORDS for the client: commit {self.SHA} / merged 0123456789abcdef"
        self.send(text, self.git(known=()))
        raw = self.log.read_text()
        for secret in ("PRIVATE-WORDS", "client", self.SHA, "0123456789abcdef", "w0:t5"):
            self.assertNotIn(secret, raw)
        for row in self.lines():
            self.assertEqual(sorted(row), ["found_in", "length", "repo", "result", "sender", "step", "time"])
        self.assertEqual(sorted(r["length"] for r in self.lines()), [8, 16])
        self.assertEqual(oct(self.log.stat().st_mode & 0o777), "0o600")

    # counts

    def test_counts_per_result_and_per_day(self):
        self.log.parent.mkdir(parents=True)
        today = MOD.time.strftime("%Y-%m-%d")
        rows = [("2020-01-01T10:00:00", "found"), (today + "T10:00:00", "found"), (today + "T11:00:00", "not_found"),
                (today + "T12:00:00", "not_checked"), (today + "T13:00:00", "not_found")]
        self.log.write_text("\n".join(json.dumps({"time": t, "sender": "x", "repo": "r", "result": r, "length": 8})
                                      for t, r in rows) + "\nnot json\n")
        out = []
        with patch.dict(MOD.os.environ, self.env, clear=True), patch.object(MOD, "emit_ok", side_effect=out.append):
            MOD.main(["commit-check-counts"])
            MOD.main(["commit-check-counts", "--days", "7"])
        self.assertEqual(out[0]["total"], {"found": 2, "not_found": 2, "not_checked": 1})
        self.assertEqual(out[0]["hits"], 5)
        self.assertEqual(sorted(out[0]["per_day"]), ["2020-01-01", today])
        self.assertEqual(out[1]["total"], {"found": 1, "not_found": 2, "not_checked": 1})
        self.assertEqual(out[1]["per_day"], {today: {"found": 1, "not_found": 2, "not_checked": 1}})
        self.assertEqual(out[1]["not_found_share_of_checked"], round(2 / 3, 4))
        self.assertEqual(out[1]["found_in"], {})   # old rows carry no found_in

    def test_counts_show_found_in_per_repo_and_step(self):
        self.log.parent.mkdir(parents=True)
        today = MOD.time.strftime("%Y-%m-%dT10:00:00")
        rows = [("found", "cloud", "mailboxes", "all"), ("found", "cloud", "mailboxes", "named"),
                ("found", "cloud", "cloud", "sender"), ("not_found", "cloud", None, None)]
        self.log.write_text("\n".join(json.dumps({"time": today, "sender": "x", "repo": r, "result": res, "length": 8,
                                                  "found_in": f, "step": s}) for res, r, f, s in rows) + "\n")
        out = []
        with patch.dict(MOD.os.environ, self.env, clear=True), patch.object(MOD, "emit_ok", side_effect=out.append):
            MOD.main(["commit-check-counts"])
        self.assertEqual(out[0]["found_in"], {"mailboxes": 2, "cloud": 1})
        self.assertEqual(out[0]["found_step"], {"all": 1, "named": 1, "sender": 1})
        self.assertEqual(out[0]["by_sender_repo"], {"cloud": {"found": 3, "not_found": 1}})

    def test_counts_without_a_log_are_zero(self):
        out = []
        with patch.dict(MOD.os.environ, self.env, clear=True), patch.object(MOD, "emit_ok", side_effect=out.append):
            MOD.main(["commit-check-counts"])
        self.assertEqual((out[0]["hits"], out[0]["total"]), (0, {}))

    def test_send_in_test_stop_mode_is_refused_so_it_writes_no_log(self):
        self.assertTrue(MOD.test_stop_refuses(["send", "x"], {"GXB_TEST_NO_REAL_IO": "1"}))


class LastTurnTest(unittest.TestCase):
    def msg(self, role, reason=None, error=None, stamp=1_765_000_000_000):
        message = {"role": role, "content": [{"type": "text", "text": "BODY MUST NOT APPEAR"}]}
        if reason:
            message["stopReason"] = reason
        if error:
            message["errorMessage"] = error
        return {"type": "message", "timestamp": stamp, "message": message}

    def test_good_last_turn_is_ended_well(self):
        facts = MOD.last_turn_facts([self.msg("user"), self.msg("assistant", "stop")], "idle")
        self.assertEqual((facts["state"], facts["failed_in_a_row"], facts["last_error"]), ("ended_well", 0, None))

    def test_error_turns_count_in_a_row_and_keep_only_a_short_error(self):
        records = [self.msg("assistant", "stop"), self.msg("user"),
                   self.msg("assistant", "error", "400 messages.3: tool_use ids were found without tool_result " + "x" * 400),
                   self.msg("user"), self.msg("assistant", "error", "400 same")]
        facts = MOD.last_turn_facts(records, "idle")
        self.assertEqual((facts["state"], facts["failed_in_a_row"], facts["last_error"]), ("failed", 2, "400 same"))
        self.assertNotIn("BODY MUST NOT APPEAR", json.dumps(facts))
        long_one = MOD.last_turn_facts(records[:3], "idle")
        self.assertLessEqual(len(long_one["last_error"]), 200)

    def test_working_tab_reports_running_and_the_turn_before(self):
        facts = MOD.last_turn_facts([self.msg("assistant", "error", "stream read error")], "working")
        self.assertEqual((facts["state"], facts["last_finished_turn"], facts["failed_in_a_row"]), ("running", "failed", 1))

    def test_running_tab_skips_its_own_tool_call_entries_to_find_the_turn_before(self):
        records = [self.msg("assistant", "error", "API 400"), self.msg("user"), self.msg("assistant", "toolUse"),
                   self.msg("toolResult"), self.msg("assistant", "toolUse")]
        facts = MOD.last_turn_facts(records, "working")
        self.assertEqual((facts["state"], facts["last_finished_turn"], facts["failed_in_a_row"]), ("running", "failed", 1))
        good = MOD.last_turn_facts([self.msg("assistant", "stop"), self.msg("assistant", "toolUse")], "working")
        self.assertEqual(good["last_finished_turn"], "ended_well")

    def test_tool_call_without_result_on_a_resting_tab_is_interrupted(self):
        self.assertEqual(MOD.last_turn_facts([self.msg("assistant", "toolUse")], "idle")["state"], "interrupted")
        self.assertEqual(MOD.last_turn_facts([self.msg("assistant", "toolUse")], "working")["state"], "running")
        with_result = [self.msg("assistant", "toolUse"), self.msg("toolResult")]
        self.assertEqual(MOD.last_turn_facts(with_result, "idle")["state"], "unknown")

    def test_user_message_after_the_error_is_flagged_and_empty_is_unknown(self):
        records = [self.msg("assistant", "error", "boom"), self.msg("user")]
        self.assertTrue(MOD.last_turn_facts(records, "idle")["user_message_after"])
        self.assertEqual(MOD.last_turn_facts([], "idle")["state"], "unknown")
        self.assertEqual(MOD.last_turn_facts([], "working")["state"], "running")

    def run_cmd(self, agent, records, pretty=False, tab_exists=True):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "s.jsonl")
            with open(path, "w") as handle:
                handle.write("cut-in-half-line\n" + "\n".join(json.dumps(r) for r in records) + "\n")
            out = []
            tab = (lambda t: {"label": "x"}) if tab_exists else MagicMock(side_effect=MOD.HerdrError("gone", "NOT_FOUND"))
            with patch.object(MOD, "agents", return_value=[agent] if agent else []), \
                 patch.object(MOD, "agent_session_path", return_value=path), \
                 patch.object(MOD, "tab_info", tab), \
                 patch.object(MOD, "emit_ok", side_effect=out.append), \
                 patch.object(MOD.sys, "stdout", new=io.StringIO()) as stdout:
                args = ["w1:t2"] + (["--pretty"] if pretty else [])
                code = MOD.cmd_last_turn(args)
            return out, stdout.getvalue(), code

    def test_command_reads_the_session_of_a_named_tab(self):
        agent = {"tab_id": "w1:t2", "name": "lane", "agent": "rpi", "agent_status": "idle"}
        out, _, _ = self.run_cmd(agent, [self.msg("assistant", "error", "API 400")])
        self.assertEqual((out[0]["state"], out[0]["last_error"], out[0]["session_found"]), ("failed", "API 400", True))

    def test_pretty_gives_one_line(self):
        agent = {"tab_id": "w1:t2", "name": "lane", "agent": "rpi", "agent_status": "working"}
        _, text, code = self.run_cmd(agent, [self.msg("assistant", "error", "API 400")], pretty=True)
        self.assertEqual(code, 0)
        self.assertEqual(text.count("\n"), 1)
        self.assertIn("running (turn before: failed); 1 failed in a row; last error: API 400", text)

    def test_tab_without_agent_says_no_agent_and_missing_tab_is_not_found(self):
        out, _, _ = self.run_cmd(None, [])
        self.assertEqual(out[0]["state"], "no_agent")
        with self.assertRaises(MOD.HerdrError):
            self.run_cmd(None, [], tab_exists=False)
        with patch.object(MOD, "agents", return_value=[]):
            with self.assertRaises(MOD.HerdrError):
                MOD.cmd_last_turn(["no-such-name"])

    def test_last_turn_is_a_read_command_in_test_stop_mode(self):
        self.assertFalse(MOD.test_stop_refuses(["last-turn", "x"], {"GXB_TEST_NO_REAL_IO": "1"}))


class ClaudeCodeSecrets(unittest.TestCase):
    """Dec 29, 2026: a Claude Code tab does not blank secrets in results."""

    def test_secrets_refused_and_plain_start_warns(self):
        import contextlib
        import io
        with self.assertRaises(MOD.HerdrError) as caught:
            MOD.refuse_no_guard_kind("claude", "lane", None, True)
        self.assertIn("does not blank", str(caught.exception))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            MOD.refuse_no_guard_kind("claude", "lane", None, False)
        self.assertIn("Tell Security", err.getvalue())
        for kind in ("pi", "rpi"):
            MOD.refuse_no_guard_kind(kind, "lane", None, True)


if __name__ == "__main__":
    unittest.main()
