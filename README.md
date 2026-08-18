<p align="center">
  <img src="https://raw.githubusercontent.com/nubbthedestroyer/wfwatch/main/docs/wordmark.svg" alt="wfwatch" width="440">
</p>

<p align="center">
  <b>Your ultracode workflow just spawned 30 subagents. This is how you watch them.</b>
</p>

<p align="center">
  <a href="https://github.com/nubbthedestroyer/wfwatch/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/nubbthedestroyer/wfwatch/ci.yml?branch=main&style=flat-square&label=CI&labelColor=1c2128"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white&labelColor=1c2128">
  <img alt="Dependencies: none" src="https://img.shields.io/badge/dependencies-none-3fb950?style=flat-square&labelColor=1c2128">
  <img alt="One file" src="https://img.shields.io/badge/one-file-bc8cff?style=flat-square&labelColor=1c2128">
  <img alt="macOS and Linux" src="https://img.shields.io/badge/macOS%20%7C%20Linux-39c5cf?style=flat-square&labelColor=1c2128">
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-58a6ff?style=flat-square&labelColor=1c2128"></a>
</p>

---

Claude Code writes one JSONL log per workflow subagent. Tailing them directly works, but
you get raw JSON — thinking blocks wrapped around base64 signatures, tool calls buried in
`input` objects, results embedded as escaped strings, and no way to tell which of the
thirty agents said what.

`wfwatch` reads the same files and renders them.

<p align="center">
  <img src="https://raw.githubusercontent.com/nubbthedestroyer/wfwatch/main/docs/screen-log.svg" alt="The log view: interleaved subagent output, each agent in its own colour" width="880">
</p>

One file. Standard library only. It never writes to your Claude Code data.

## Install

Pick whichever you already use.

```bash
uv tool install git+https://github.com/nubbthedestroyer/wfwatch
```

```bash
pipx install git+https://github.com/nubbthedestroyer/wfwatch
```

Or take the single file, which is the whole program:

```bash
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/nubbthedestroyer/wfwatch/main/wfwatch.py -o ~/.local/bin/wfwatch && chmod +x ~/.local/bin/wfwatch
```

There is nothing to configure and nothing to install alongside it. Python 3.10 or newer,
macOS or Linux. (`--list` and `--print` also work on Windows; the full-screen view needs
`pip install windows-curses`.)

## Use

```bash
wfwatch
```

Three screens: workflows, then agents, then the log.

### Workflows

Every workflow for the project matching your current directory, newest first.
`A` widens it to every project under `~/.claude/projects`.

```
 api-phase-3               5 agents  3 running    3m ago    my-app
 api-phase-2               9 agents  completed    16h ago   my-app
 schema-migration-recon    3 agents  completed    4d ago    other-project
```

### Agents

The workflow's own ordering and phase grouping, with the labels the workflow script gave
each agent, and what each one is doing right now.

<p align="center">
  <img src="https://raw.githubusercontent.com/nubbthedestroyer/wfwatch/main/docs/screen-agents.svg" alt="The agent list, grouped by workflow phase" width="880">
</p>

`✓` finished, `▸` running, `·` queued. Elapsed time counts up while an agent is in flight.
Pick one agent, or `all agents` for every log merged and interleaved by timestamp.

### The log

```
20:04:38 build:switcher        ~ thinking   I should verify the exact signature of
                                            tx::with_workspace_read before writing
                                            the code.
20:04:39 build:switcher        > Bash — Read tx signatures
                                            sed -n '100,200p' src/services/tx.rs
20:04:39 build:switcher          result     /// Run `f` inside one read-write transaction
                                            … +48 more lines
20:04:41 build:shell-dashboard  ● says      Both files are written and compiling.
```

Thinking is unwrapped from its signature blob. Tool calls collapse to one line — Bash
shows its description and command, Read/Write/Edit the path, Edit a short diff. Results
truncate to 8 lines with a count, errors are red. Each agent keeps a stable colour so
interleaved output stays readable, and times are shown in your timezone. It follows the
tail live.

| Key | |
|---|---|
| `j` `k` `↑` `↓` | scroll (pauses follow) |
| `PgUp` `PgDn` | page |
| `g` `G` | top / bottom |
| `f` | follow on/off |
| `t` | thinking on/off |
| `r` | tool results on/off |
| `/` `n` `N` | search, next, previous |
| `a` | cycle to a single agent |
| `w` | wrap tight / full width |
| `q` | back |

## Without the TUI

```bash
wfwatch --print                  # format and follow the newest workflow to stdout
wfwatch --print --no-follow      # …and stop at the end instead of waiting
wfwatch --print --tail 200       # start from the last 200 events, not from the top
wfwatch --print --agent build:api   # one agent's stream
wfwatch --list --all             # one line per workflow, every project
wfwatch --list --json            # the same, for scripts
wfwatch path/to/wf_abc123        # skip the pickers
```

`--print` is the drop-in for `tail -f`, colour and all. It pipes fine — colour switches
itself off when stdout is not a terminal, and `NO_COLOR` is honoured.

```bash
# the id of every workflow still running, anywhere
wfwatch --list --json --all | jq -r '.[] | select(.running > 0) | .id'
```

<details>
<summary><b>All the flags</b></summary>

| Flag | |
|---|---|
| `DIR` | a workflow directory, or anything above exactly one |
| `--all` | cover every project, not just the current one |
| `--print` | no TUI: format the merged stream to stdout and follow |
| `--list` | list the workflows and exit |
| `--json` | with `--list`, emit JSON |
| `--agent ID_OR_LABEL` | with `--print`, restrict to one agent |
| `--no-follow` | with `--print`, stop at the end of what exists |
| `--tail N` | start from the last N events instead of all history |
| `--max-events N` | events held in memory before the oldest are dropped |
| `--color auto\|always\|never` | colour in `--print` output |
| `--projects-dir PATH` | where the Claude Code projects live |
| `-V`, `--version` | print the version |

</details>

## Where it reads from

Nothing is written; every file is opened read-only.

```
~/.claude/projects/<project-slug>/<session-id>/
  subagents/workflows/<wf-id>/agent-<id>.jsonl   the per-agent event logs
  workflows/<wf-id>.json                          labels, phases, state, tokens
```

The agent logs carry only a hex `agentId`. The labels (`build:switcher`), the phase
grouping, per-agent token counts and run state all live in the workflow's run-state file,
so `wfwatch` reads both and joins them on the id. An agent with a log but no run-state
entry still appears, under an `other` group — nothing is hidden.

If your Claude Code configuration lives somewhere else, `CLAUDE_CONFIG_DIR` is honoured,
and `--projects-dir` overrides both.

This is all undocumented internal layout, so a Claude Code update could move it. `wfwatch`
degrades rather than crashes: no run-state file just means hex ids instead of labels. A
workflow that is still starting up has no run-state file at all, so it opens as hex ids
and renames itself the moment the file appears — you do not have to leave and come back.

## When it finds nothing

- **"no workflow logs found"** — you are probably in a different directory from the one
  Claude Code was started in. Press `A`, or use `--all`.
- **A workflow you can see in Claude Code is missing** — it has not written an agent log
  yet. Workflows appear as soon as their first subagent starts.
- **Hex ids instead of labels** — the run-state file is not there yet. It appears once the
  workflow has progress to record.

## Contributing

One file, no dependencies, never writes to your data — those constraints are the point of
the tool, and they are not up for negotiation. Everything else is fair game. See
[CONTRIBUTING.md](CONTRIBUTING.md).

```bash
python3 -m unittest discover -s tests -t .
```

## Licence

MIT — see [LICENSE](LICENSE).
