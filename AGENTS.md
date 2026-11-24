# herdr-cli

Talk to herdr in workspaces and tabs. Do not pass pane ids. Do not patch herdr. Formerly `agents-cli` (that name still works as a symlink).

This repo is public. No client names, family details, phone numbers, ~/projects/hq paths, workspace ids or server IPs. Before any push: check the repo's visibility and run 'git log origin/main..'.

Journal: after a send, herdr-cli calls a journal module if one is set: `HERDR_CLI_JOURNAL=/path/to/module.py`, or that path on one line in `~/.config/herdr-cli/journal`. Neither set: no journal. Examples below use placeholder ids (`w0:t37`).

## Commands

```bash
herdr-cli workspaces
herdr-cli tabs --workspace admin
herdr-cli spawn research --workspace admin --cwd ~/projects/admin [--index 1]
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
herdr-cli unstar --all [--workspace acme]
herdr-cli rename w0:t37 "New label"        # keeps nothing; pass the star yourself if wanted
herdr-cli move w0:t37 --index 0            # 0 = leftmost tab in its workspace
herdr-cli move-workspace hq --index 0      # 0 = first workspace

herdr-cli status [--workspace acme] [--stale-hours 24] [--questions] [--pretty]
```

**agy** = the way to use Google's top Gemini models, on Christian's Google AI Ultra subscription ($99 level, about 5x Pro quota). Consumer terms: prompts are kept, may train, human review. agy tabs do personal and GXB-internal work only: never client repos, client data, client calls or family health data. Never route the subscription through cliproxy. `agy models` lists models. Any kind herdr does not know is refused by herdr and the error comes back as JSON.

**agy block** (Security, Nov 24): `start` and `spawn --kind agy` refuse when the folder the tab runs in (`--cwd`, else the pane's or workspace's folder, resolved with realpath, so symlinks and subfolders count) is inside a client project. `send` and `ask` refuse when the target is an agy tab and the sender (`$HERDR_TAB_ID` / `$HERDR_WORKSPACE_ID`) is in a client manager's workspace. The client list is not in this repo: it is every manager entry marked `client: true` (or `private: true`) in the managers file, using the entry's `workspace`, `cwd` and `repos` (repos resolve under `HERDR_CLI_PROJECTS`, default `~/projects`). Set the file with `HERDR_CLI_MANAGERS`, or put its path on one line in `~/.config/herdr-cli/managers`. It fails closed: no path, an unreadable file, or a file with no client marked means every agy start is refused. Needs PyYAML. Error code `AGY_BLOCK`. Other kinds and sends to non-agy tabs are unaffected.

Target is a **tab id** (`w0:t37`) or an agent **name**. `--kind` defaults to `pi`. `spawn` creates a tab (`--no-focus`) then starts the agent; `--index` moves it after start.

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
- Snapshots/restore stay in `herdr-agents-cli`.
- Manager system conventions: `~/dotfiles/docs/managers.md`.
