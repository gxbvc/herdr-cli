# herdr-cli

Workspace and tab wrapper around [herdr](https://herdr.dev). Create a tab, launch an agent in it, send it work. Prompt text is one argv element so markdown headings and `--` are safe.

Python 3 stdlib only. Requires `herdr` on PATH.

## Setup

```bash
ln -sf ~/tools/herdr-cli/herdr-cli ~/bin/herdr-cli
```

## Usage

```bash
herdr-cli workspaces
herdr-cli tabs --workspace admin
herdr-cli spawn research --workspace admin --cwd ~/projects/admin
cat task.md | herdr-cli send w0:t37 --wait
```

rpi tabs: herdr 0.9.1 cannot `agent prompt` an rpi tab, so `send` types the text into its pane (`herdr pane send-text`) and presses Enter, each step with a 3 s timeout, and returns ok JSON with `via: pane-send-text`. `--wait`/`--until` are refused for rpi. A message sent while the rpi tab is busy is queued by rpi. For rpi, `send` first waits (up to 10 s) until the tab has drawn its input box, then after Enter it looks at the box and presses Enter again (up to 4 times, never retyping) while the text is still in it. The JSON has `submitted` (true, false, or null when the screen cannot be read) and `enter_retries`.

agy tabs: `herdr-cli start NAME --tab T --kind agy [--model M] [-- agy flags]` (also `spawn`). herdr starts agy itself, so `--model` and anything after `--` reach agy unchanged. agy = the way to use Google's top Gemini models, on Christian's Google AI Ultra subscription ($99 level, about 5x Pro quota). Consumer terms: prompts are kept, may train, human review. agy tabs do personal and GXB-internal work only: never client repos, client data, client calls or family health data. Never route the subscription through cliproxy.

grok tabs: `herdr-cli start NAME --tab T --kind grok [--model M]`. herdr starts the Grok CLI itself. It gets the same client block as agy, and it never runs a secret lane (no secret guard).

Tiers: `herdr-cli start NAME --tab T --tier smart|mid|dumb [--secrets]` picks the provider, kind and model from `tiers.toml` by quota left (`agent-usage-cli`). See `AGENTS.md`.

See `AGENTS.md` for the agent-facing cheatsheet.
