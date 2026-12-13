# aftercode

A side-pane TUI for Claude Code. While you work, it reviews each prompt you send and, after every turn that changes code, teaches the one technique that made the change work.

- **PROMPT card:** a short review of the prompt you just sent. Either `OK`, or one weakness with a rewritten prompt you can copy.
- **LESSON card:** after a turn with edits, one key point, why this change needed it, a snippet taken from the change, and pitfalls to watch.
- **Lessons tab:** every lesson so far, with a domain filter.
- **Review tab:** topics you marked for review, and how often each prompt weakness showed up.

Labels are in English. Card content is in Turkish or English; press `l` to switch.

```text
┌ PROMPT · billing-api · 21:04 ────────────────────────┐
│ IMPROVE · no-acceptance-criteria                      │
│ Issue    <one sentence>                               │
│ Rewrite  <improved prompt>                            │
└──────────────────────────────────────── [c] copy ────┘
┌ LESSON · billing-api · sql / window-functions · 3× ──┐
│ KEY POINT  <≤ 2 sentences>                            │
│ WHY HERE   <1 sentence>                               │
│ SNIPPET    <≤ 8 lines>                                │
│ WATCH OUT  • <1 sentence>                             │
└──────────────────────────── [f] review  [k] known ───┘
```

Not affiliated with or endorsed by Anthropic.

## How it works

`aftercode install` registers three async hooks in Claude Code: `UserPromptSubmit`, `PostToolUse` (`Edit|Write`) and `Stop`. Each one runs a small POSIX shell script, `~/.aftercode/bin/aftercode-emit`. The script writes the hook payload to `~/.aftercode/spool/` only while the `aftercode` monitor is running; otherwise it exits at once. Because the hooks are async, they do not slow Claude Code down. They never write anything back into your session.

While the monitor is running, it watches every Claude Code session on this machine, in every project, not only the one in the pane next to it.

The monitor reads the spool and sends each review or lesson to `claude -p`. Each call is headless, with no tools, no MCP servers, no hooks, no `CLAUDE.md` files and no session persistence, and it runs in `~/.aftercode/sandbox/`.

## Requirements

- macOS. On Linux, the test suite passes in CI on Ubuntu, but aftercode has not been tried with real Claude Code sessions there.
- Python 3.11 or newer.
- The Claude Code CLI (`claude`) on your `PATH`, logged in to your Claude plan, or an `ANTHROPIC_API_KEY` if you set `evaluator.auth = "api_key"`.

Tested with Claude Code 2.1.346. There is no minimum version; `aftercode doctor` warns if your version is older.

## Install

```bash
pipx install aftercode      # or: uv tool install aftercode
aftercode install
aftercode
```

`aftercode install` changes `~/.claude/settings.json`:

- It shows the diff and asks before it writes anything.
- Before writing, it saves a backup next to the file: `~/.claude/settings.json.aftercode-bak-YYYYmmdd-HHMMSS`.
- It only adds its own three hook entries; other hooks and settings stay as they are.
- If `settings.json` is a symlink, it updates the file the link points to and puts the backup next to the link.
- It copies the emitter script from the package to `~/.aftercode/bin/aftercode-emit`.
- Running it again changes nothing.

Run `aftercode doctor` to check the setup. It checks the Claude Code version, the hooks, the emitter, the spool and your login, and the login check makes one evaluator call.

## Use

Start `aftercode` in a terminal pane at least 60 columns wide, then use Claude Code as usual in another pane.

The header shows the state (`LISTENING`, `PAUSED`, `EVALUATING n`, `CAP REACHED`, `AUTH ERROR`), the number of sessions, the content language, today's evaluator calls against the daily cap, and the auth mode.

| Key | Action |
|---|---|
| `1` `2` `3` | Live, Lessons, Review tab |
| `↑` `↓` | Select a card or row |
| `f` | Mark the selected lesson's topic for review |
| `k` | Mark the topic as known; it is not taught again |
| `l` | Switch the content language (TR ↔ EN) for new cards |
| `t` | Regenerate the selected card in the other language (one evaluator call) |
| `c` | Copy the selected rewrite (`pbcopy` on macOS, otherwise OSC 52 through the terminal) |
| `p` | Pause or resume; while paused, no evaluator calls are made |
| `q` | Quit |

Prompts that start with `/`, prompts shorter than `prompt_review.min_chars`, and background-task notifications are not reviewed. Turns without edits get no lesson.

## Cost

Every evaluator call runs through your own `claude` CLI, so it counts against your own Claude plan or API key.

By default:

- prompt reviews use `haiku` and lessons use `sonnet`;
- at most 200 calls a day (`evaluator.max_calls_per_day`);
- `p` pauses all calls;
- `prompt_review.enabled = false` turns prompt reviews off entirely.

In testing with Claude Code 2.1.346, the CLI reported about $0.0002–0.002 per prompt review and $0.02–0.07 per lesson. A lesson costs more when the turn's edits are larger: the edits are part of its input, up to `capture.max_chars_total` (24,000 characters). These figures are the CLI's own client-side estimates (`total_cost_usd`), not billed amounts.

## Data and privacy

Everything stays in `~/.aftercode/` (mode 0700):

| Path | Content |
|---|---|
| `spool/` | Hook payloads waiting to be read; each file is deleted after reading |
| `aftercode.db` | SQLite: prompt reviews, lessons, topics, call log |
| `aftercode.log` | Errors and skipped jobs |
| `config.toml` | Your settings (optional) |
| `bin/`, `sandbox/` | The emitter and the evaluator's working directory |

- There is no telemetry, and `aftercode` makes no network calls of its own. The only network traffic comes from the `claude -p` calls.
- Prompt text is stored cut to `store.max_prompt_chars`.
- Each lesson stores a code snippet of at most 8 lines (`lesson.snippet_max_lines`), copied from the change in your repository.
- Full diffs, Claude's replies and hook payloads are not stored.
- Edits to files matching `capture.exclude_globs` are never sent to the evaluator. The defaults include `.env*`, `*.pem` and `*.key`.

## Configuration

Optional file: `~/.aftercode/config.toml`. The values below are the defaults.

```toml
lang = "en"                      # "tr" | "en"; default: "tr" if LANG starts with "tr", else "en"

[evaluator]
auth = "plan"                    # "plan" | "api_key" (needs ANTHROPIC_API_KEY)
timeout_s = 60
max_parallel = 1
max_calls_per_day = 200

[models]
prompt_review = "haiku"
lesson = "sonnet"

[prompt_review]
enabled = true                   # false: no prompt reviews, no PROMPT cards
min_chars = 40
context_prompts = 3
rewrite_max_words = 120
input_prompt_chars = 4000
input_previous_chars = 1000

[lesson]
max_words = 90
snippet_max_lines = 8
max_pitfalls = 2
topics_limit = 200

[capture]
exclude_globs = [".env*", "*.pem", "*.key", "*.lock", "node_modules/**", "dist/**", "*.min.*"]
max_chars_per_file = 6000
max_chars_total = 24000

[spool]
poll_ms = 300
stop_settle_ms = 1500
deferred_timeout_s = 600

[store]
retention_days = 0               # 0 = keep everything
max_prompt_chars = 2000
```

## Commands

| Command | What it does |
|---|---|
| `aftercode` | Start the monitor TUI |
| `aftercode install` | Register the hooks in `~/.claude/settings.json` and copy the emitter |
| `aftercode uninstall` | Remove only the aftercode hooks (with a backup) |
| `aftercode doctor` | Check Claude Code, hooks, emitter, spool and login (one evaluator call) |
| `aftercode replay <dir>` | Feed recorded hook payloads (`*.json`) into the spool |

## Troubleshooting

- **`AUTH ERROR` in the header:** `claude -p` has no usable login. Run `claude` and use `/login`, or set `ANTHROPIC_API_KEY` in `api_key` mode.
- **`ERROR` card:** the evaluator call failed. Details are in `~/.aftercode/aftercode.log`; failed jobs are not retried.
- **No cards at all:** run `aftercode doctor`, and make sure only one `aftercode` monitor is running.

## Uninstall

```bash
aftercode uninstall           # removes the hooks; backup as above
pipx uninstall aftercode      # or: uv tool uninstall aftercode
rm -rf ~/.aftercode           # optional: deletes reviews, lessons, logs and the emitter
```

Run `aftercode uninstall` before deleting `~/.aftercode`. Otherwise the hooks would point to a missing script.

## License

MIT
