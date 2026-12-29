# herdr-cli

Talk to herdr in workspaces and tabs. Do not pass pane ids. Do not patch herdr. Formerly `agents-cli` (that name still works as a symlink).

This repo is public. No client names, family details, phone numbers, ~/projects/hq paths, workspace ids or server IPs. Before any push: check the repo's visibility and run 'git log origin/main..'.

Journal: after a send, herdr-cli calls a journal module if one is set: `HERDR_CLI_JOURNAL=/path/to/module.py`, or that path on one line in `~/.config/herdr-cli/journal`. Neither set: no journal. Examples below use placeholder ids (`w0:t37`).

## Commands

```bash
herdr-cli workspaces
herdr-cli tabs --workspace admin
herdr-cli spawn research --workspace admin --cwd ~/projects/admin [--index 1]
herdr-cli spawn research --workspace admin --tier b [--secrets] [--cwd ~/projects/admin]
herdr-cli start research --tab w0:t37 --kind pi
herdr-cli start gem --tab w0:t37 --kind agy --model MODEL   # agy tab; flags after -- pass through
cat task.md | herdr-cli send w0:t37 --wait
# From inside a herdr tab, send and ask start the text with "[<workspace> <tab id> <label>] "
# (for example "[gov w0:tE Manager] "), so the reader knows the sender. Slash commands
# like /new get no prefix; --no-prefix turns it off.
herdr-cli ask research --file task.md --timeout 60000
herdr-cli read w0:t37
herdr-cli wait w0:t37

herdr-cli star w0:t37 [more...]            # adds the star emoji prefix to the label
herdr-cli unstar w0:t37                    # removes it
herdr-cli unstar --all [--workspace WORKSPACE]
herdr-cli rename w0:t37 "New label"        # keeps nothing; pass the star yourself if wanted
herdr-cli move w0:t37 --index 0            # 0 = leftmost tab in its workspace
herdr-cli move-workspace hq --index 0      # 0 = first workspace

herdr-cli status [--workspace WORKSPACE] [--stale-hours 24] [--questions] [--pretty]
herdr-cli last-turn w0:t37 --pretty       # read only: did the lane's last turn end well, fail, or is it running?
```

`last-turn TAB` reads the end of the tab's session file (stop reasons and a 200-character error only, never message text) and the herdr status. `state` is `running` (the tab is working; `last_finished_turn` says how the turn before ended), `ended_well`, `failed` (`failed_in_a_row`, `last_error`), `interrupted` (aborted, or a tool call with no result on a resting tab), `no_agent` (the tab has no process) or `unknown`. Run it before you wait on a lane: `send` says ok when the text reaches the tab, not when the tab answers. A lane with `failed` and `failed_in_a_row` 2 or more is in a broken conversation: tell its manager or Overseer; do not keep sending.

**agy** = the way to use Google's top Gemini models, on Christian's Google AI Ultra subscription ($99 level, about 5x Pro quota). Consumer terms: prompts are kept, may train, human review. agy tabs do personal and GXB-internal work only: never client repos, client data, client calls or family health data. Never route the subscription through cliproxy. `agy models` lists models. Any kind herdr does not know is refused by herdr and the error comes back as JSON.

**agy first run and failed starts**: in a new folder agy asks "Do you trust the contents of this project?" (choices `> Yes, I trust this folder` / `No, exit`). `start` waits for ready; when the screen shows exactly those three lines it sends Enter. Any other block is never answered: `start` stops the agent (Ctrl-C), frees the name and fails with `START_BLOCKED` (`START_TIMEOUT`, `START_FAILED` for a timeout or an exit). grok shows no first-run prompt. A name held by a pane that is gone, or by a failed start in the same tab, is freed at the next `start`. Tests: `test_first_run.py`.

**agy block** (Security, Nov 24): `start` and `spawn --kind agy` refuse when the folder the tab runs in (`--cwd`, else the pane's or workspace's folder, resolved with realpath, so symlinks and subfolders count) is inside a client project. `send` and `ask` refuse when the target is an agy tab and the sender (`$HERDR_TAB_ID` / `$HERDR_WORKSPACE_ID`) is in a client manager's workspace. The client list is not in this repo: it is every manager entry marked `client: true` (or `private: true`) in the managers file, using the entry's `workspace`, `cwd` and `repos` (repos resolve under `HERDR_CLI_PROJECTS`, default `~/projects`). Set the file with `HERDR_CLI_MANAGERS`, or put its path on one line in `~/.config/herdr-cli/managers`. It fails closed: no path, an unreadable file, or a file with no client marked means every agy start is refused. Needs PyYAML. Error code `AGY_BLOCK`. Other kinds and sends to non-agy tabs are unaffected (except grok, next).

**One open pair** (Dec 28, 2026): a line `SENDER_TAB TARGET_TAB` in `~/.config/herdr-cli/agy-open-pairs` lets exactly that client manager tab send or ask to exactly that agy tab, one direction for each line. The text must pass the program named in `~/.config/herdr-cli/secret-check` (`PROGRAM scrub --require-table`: unchanged text back = ok); no program, an error or a found secret = nothing is sent. Only the owner adds a line. The sender's tab must be proven, too (`real_pane`).

**Moved tabs** (Dec 28, 2026): a tab moved to another workspace keeps its old `HERDR_*` ids in the environment. `send`, `ask`, `start` and `spawn` first ask herdr for the pane's place now (`herdr pane get OLD_ID` answers with the new ids) and use it only when that pane's shell is a parent of this process; without proof the environment stays as it was.

**grok** (card 6553): `--kind grok` is a herdr kind (`herdr agent start --kind grok`), so `--model M` and flags after `--` pass through. It gets the agy block above with the same client list: `start`/`spawn` refuse in a client project (`GROK_BLOCK`), `send`/`ask` to a grok tab refuse from a client manager's workspace. It also never runs a secret lane: `start` refuses `--secrets`, a manager or HQ role tab (see Tiers) and a name that is a manager or HQ role; `spawn` refuses the HQ workspace. `start --kind agy --secrets` is refused too, and so is `--kind claude --secrets` (Dec 29, 2026: Claude Code does not blank secrets in results; without `--secrets` it starts with a one-line warning).

**Tiers** (card 6553): `herdr-cli start NAME --tab T --tier s|a|b|c [--secrets] [-- flags]` and `herdr-cli spawn NAME --workspace W --tier s|a|b|c [--secrets] [-- flags]` (legacy aliases `smart=a`, `mid=b`, `dumb=c` still work) pick the kind, model, and reasoning effort, so do not pass `--kind` or `--model` with `--tier` (refused: one way to choose). The table is `tiers.toml` in this repo (`HERDR_CLI_TIERS` overrides the path): one row per qualifying provider and tier, with `model`, optional `effort` (`--thinking` for pi/rpi, `--reasoning-effort` for grok, encoded in model id for agy), `kind`, `client_ok`, `secret_guard` and a comment per row. Tiers match Artificial Analysis Intelligence Index v5 bands (`s` peak, `a` frontier workhorse, `b` everyday coding, `c` fast/mechanical), so a high-tier request never drops onto a weaker provider (for example Grok sits in `c` only, and Fireworks open models sit in `b` and `c` only). The loader refuses `secret_guard = true` on a kind that is not pi or rpi. When Security's terms table clears a provider for client work, set `client_ok = true` on its rows. Claude's number comes from `agent-usage-cli`: the claude CLI first, else the local usage collector (the `why` text shows it as `claude N% left`). With the collector down Claude has no number and sits in the "no usage data" group, as before.

Pick: keep the rows the filters allow, read `agent-usage-cli`, and drain any provider listed in `settings.prefer_first.<tier>` first while it has at least `floor_pct` left (today `c = ["grok"]`, so C-tier work burns Grok subscription credits before Anthropic Haiku, Codex, or agy). Otherwise take the provider with the most quota left in its tightest window (Claude 5-hour and weekly, Codex whatever it reports, Grok weekly, agy the Gemini 5-hour and weekly). A provider with less than `floor_pct` left is used only after every other. Ties go by `settings.order`. Providers with no number (Fireworks is pay per token; Claude when its usage cannot be read) sit after those with a number, by the same order; Fireworks is last because it costs money. The output has `tier`, `provider`, `model`, optional `effort`, `why` (the numbers compared), `compared` and `filters`.

Cooldowns (Tasks 88cb39cc): before ranking, `--tier` reads the live usage cooldowns of CLIProxy's credentials with `ruby ~/tools/agent-usage-cli/ruby/bin/cooldowns` (`HERDR_CLI_COOLDOWNS` overrides the command). A row is skipped when every credential of its provider (`cooldown` key in `tiers.toml`: claude, codex) is disabled or in a running cooldown for that row's model; `filters` and stderr say which and until when. All allowed rows cooling: refused with `TIER_COOLDOWN`. A list that cannot be read skips nothing and adds a note to `why`. `status` shows `status: "blocked"` (and `blocked_reason`, `herdr_status`) for a lane whose newest assistant message is a usage-limit error (429, quota, cooldown).

Filters (in code): a client project (the tab's cwd, same test as the agy block) keeps only `client_ok` rows. A secret lane keeps only `secret_guard` rows: `--secrets`, or a target that is a manager or HQ role tab (name is a manager `agent` or HQ role in the managers file or in `settings.secret_names`; the tab is in the HQ workspace; the leftmost tab of a manager workspace; the label ends in "manager"). A production app also keeps only `secret_guard` rows: the tab's folder (or a parent, or the main checkout of its git worktree) has `config/deploy.yml`, so the lane can reach production runners and deploys (Nov 26: crime, permits and a Maps lane in places got agy). Both fail closed: an unreadable managers file or unknown folder counts as client and secret. When a filter drops agy or grok, `start` prints one line on stderr: `herdr-cli: --tier skips agy, grok: REASON`. No row left: `TIER_NO_PROVIDER`. A bad table: `TIER_CONFIG`.

**Claude after another model** (Tasks 17147, Dec 18): Anthropic blocked Claude requests ("violate Anthropic's Terms of Service", reason "reverse engineering or duplicating model outputs") in sessions that ran on a non-Anthropic model and then went on in the same session on Claude. `start` and `spawn` (kind pi or rpi) check the session when the agent flags reuse one (`--continue`/`-c`, `--session X`, `--fork X`; X is a path or a partial id): the newest file for `--continue` (rpi: the per-name folder, the cwd folder first; pi: the cwd folder under `~/.pi/agent/sessions`, or `--session-dir`), every matching file for a partial id. They read only the `type`, `role` and `model` fields. The run model is `--model` (or the tier pick), else the session's last model. When that is Claude and the session holds one or more non-Anthropic replies, they refuse with `NON_ANTHROPIC_SESSION` and print the fresh-start command (`herdr-cli start NAME --tab TAB --kind K --model M --replace`): write a handoff first and tell the new session to read it. `--resume`/`-r` on Claude is refused with `SESSION_NOT_CHECKED` (a menu picks the file, so it cannot be checked; pass `--session PATH`). A non-Claude target may continue any session. `spawn` closes the tab it made when it refuses. `start --dry-run` shows `session_check` (with `refused` when it would refuse). A model switch inside a running session (`/model`) is not covered here. Tests: `SessionModelGuardTest`.

**Busy panes** (pc_97e72126): `start` types into the tab's pane, so it refuses the caller's own tab (`$HERDR_TAB_ID`, code `OWN_TAB`) and a pane where herdr already lists an agent (`PANE_BUSY`). A failed start of the same name in that pane (pending or blocked) is not busy. `--replace` skips both checks. Make a new tab with `spawn` instead.

**Shell prompt and --replace** (pc_6d93e3e0): `start` types the launcher only when the pane is at a shell prompt (`herdr pane process-info`: the foreground process group is the shell), else `PANE_NOT_AT_PROMPT`. Never into a running program. `--replace` first stops the agent herdr lists on the pane: SIGTERM to the exact PIDs in the pane's foreground group (from herdr; never the shell, never pkill or killall), then waits up to 15 s for the prompt and starts. It refuses, and types nothing: when herdr cannot read the processes or the prompt does not come back (`REPLACE_NO_PROMPT`; the message lists the PIDs signalled), when the program is not an agent herdr lists (`REPLACE_NOT_AGENT`, nothing signalled), and when the agent is the one running this command (`REPLACE_OWN_AGENT`, nothing signalled). The output has `replaced: {agent, name, pids}`.

**Stale name and --replace**: herdr can keep an agent name for the pane after the agent process exited. `start --replace` that fails with `agent_name_taken` checks the holder: when the ONLY holder is the pane being restarted (the error lists no other pane, `agent list` shows the name on no other pane, the pane is at a shell prompt) it runs `herdr pane release-agent PANE --source herdr-cli --agent KIND` and retries the start ONCE. A holder in another pane, an unknown holder or a failed release: no release, today's error. A failed retry stops (`START_FAILED`, no second retry). Without `--replace` nothing is released. Same rule as lane-failover. Tests: `ReplaceNameTakenTest`.

**No false ok** (`EDITOR_OPEN`, `NOT_SUBMITTED`): for rpi, `send` fails when an editor is in front of the pane (rpi's Ctrl+G; nothing is typed) or when the text is still in the input box. Look at the tab before you send again.

**Send to a shell** (`SEND_TO_SHELL`): `send` reads `herdr pane process-info` for the target pane before it types. When the pane's foreground process group is the shell itself (the agent exited; same test as `start`), it refuses with one line and types nothing. `--allow-shell` overrides. When herdr cannot read the process info, the send goes on as before. `ask` is not checked. Tests: `SendToShellTest`.

**Commit-id check** (Tasks 15412, log only): after a `send` is delivered, hex strings of 7 to 40 characters that stand right after a commit word (`commit`, `main`, `live`, `merged`, `deployed`, `head`, `sha`, any case, with at most two plain letter words between, for example `merged at abc1234`) are looked up with `git cat-file --batch-check ID^{commit}` in this order (Overseer, Dec 15, widened because the sender-repo-only check said not_found for 64% of hits: Cloud and Misc lanes name commits of other repos): 1. the repo of the sender's cwd (`step` sender); 2. every repo the message names, as a folder name word or the repo part of `owner/repo` (`named`); 3. every git repo one level below `~/projects` and `~/tools` (`all`; env `HERDR_CLI_COMMIT_ROOTS` overrides, colon list). Step 3 reads the object stores directly (loose folders and pack `.idx` files, a few ms for about 320 repos) and runs git only in repos that hold an id with that prefix, so a send costs no hundreds of git processes. The first repo that holds the commit wins. If nothing holds it and the message names a repo, ONE `git fetch --all --no-tags` of each named repo (at most two, at most once per 5 minutes per repo, 5 s total) runs and the lookup repeats (`fetched`). No other repo is fetched. Local lookups share 2 s; a budget stop, a timeout, or a short id that fits two commits is `not_checked`; a miss in every repo is `not_found`. **Report only: no mark is added to any message. Turn the "(not found)" mark on only when `not_found_share_of_checked` stays under 0.05 over 7 days (Overseer, Dec 15).** Digit-only strings and other hex strings are ignored. The message is never changed and the check cannot fail or delay the send (it runs after delivery inside a catch-all). ONE JSON line per distinct hit goes to `~/.local/state/herdr-cli/commit-check.log` (`HERDR_CLI_COMMIT_LOG` overrides): `time`, `sender` (tab id or `tmux:SESSION`), `repo` (folder name only), `result` (`found`, `not_found`, `not_checked`), `length` of the hex string, `found_in` (repo folder where it was found, or null) and `step`. No message text, no hex string. `herdr-cli commit-check-counts [--days N]` prints totals per result and per day, `found_in` per repo (a per-repo found column), `found_step`, `by_sender_repo` (top 15) and `not_found_share_of_checked`. Rows from before Dec 15 have no `found_in` and are mostly sender-repo-only misses: for the 5% test read `--days` from the first full day after the change. Tests: `CommitCheckTest`.

**Dry run**: `start ... --dry-run` runs every check and the tier pick, prints the pick, `why`, the pane's agent, `at_shell_prompt` and `would_stop_pids`, and stops, types and starts nothing. A provider below `floor_pct` shows in `why` as `codex 3% left (week 3%): below the 5% floor, used only after every other provider`.

Target is a **tab id** (`w0:t37`) or an agent **name**. `--kind` defaults to `pi`. `spawn` creates a tab (`--no-focus`) then starts the agent; `--index` moves it after start.

Before creating the tab, `spawn` checks the 5-minute system load. Above `HERDR_SPAWN_LOAD_LIMIT` (default 40), it prints one waiting line to stderr and checks again every 10 seconds. It starts anyway after 5 minutes. `0` disables the check; an invalid limit uses the default. Use `spawn --no-load-wait` for an urgent handoff that needs a new tab. `start` does not wait.

JSON: `{"ok":true,"data":...}` or `{"ok":false,"error":"...","code":"..."}`. `status --pretty` prints a table instead.

## status

Plain code, no LLM. For each agent tab it reads herdr and the pi session file:
`idle_hours` (session file age), `ends_with_question` (last assistant text ends with `?`),
`last_user_at`, `last_assistant_at`, `context_tokens`, `last_assistant_tail`, `starred`, `index`.
`--questions` keeps only tabs waiting on a question. `--stale-hours N` keeps tabs idle at least N hours.

## Notes

- A tab is the top-bar item in a workspace. The terminal inside it is a pane; this CLI hides that.
- Stars: the label prefix is the star emoji. pios uses the same prefix (`pios/rails/app/models/herdr/tab.rb`).
- `move` and `move-workspace` call the socket API directly (`tab.move`, `workspace.move`), since the herdr CLI has no move command.
- Prompt text is one argv, so leading `#` and `--` are safe. Prefer `--file` or stdin.
- `start` retries `agent_pane_busy` until the new tab's shell is up.
- Start settings per agent name: `~/.config/herdr-cli/start-env.json` (local, never in this repo), `{"NAME": {"VARIABLE": "~/path"}}`. rpi of a listed name starts with those variables; a file that cannot be read stops the start.
- Snapshots/restore stay in `herdr-agents-cli`.
- Manager system conventions: `~/dotfiles/docs/managers.md`.
