# wfwatch

A terminal UI for watching the subagents an [ultracode](https://claude.com/claude-code)
workflow spawns in Claude Code.

Claude Code writes one JSONL log per workflow subagent. Tailing them directly works,
but you get raw JSON — thinking blocks wrapped around base64 signatures, tool calls
buried in `input` objects, results embedded as escaped strings. `wfwatch` reads the
same files and renders them, and lets you pick which agent you are watching.

Python 3.10+, standard library only. No dependencies.

## Install

```sh
curl -o ~/.local/bin/wfwatch https://raw.githubusercontent.com/nubbthedestroyer/wfwatch/main/wfwatch
chmod +x ~/.local/bin/wfwatch
```

Or clone and symlink it anywhere on your `PATH`.

## Use

```sh
wfwatch
```

Three screens: workflows, then agents, then the log.

### Workflows

Every workflow for the project matching your current directory, newest first.
`A` widens it to every project under `~/.claude/projects`.

```
 api-phase-3               5 agents  running      3m ago    my-app
 api-phase-2               9 agents  completed    16h ago   my-app
 schema-migration-recon    3 agents  completed    4d ago    other-project
```

### Agents

The workflow's own ordering and phase grouping, with the labels the workflow script
gave each agent.

```
 Agent                        Model      Tokens      Time  last activity
 all agents                                                merged, interleaved
 Build
 build:session-store       ✓  opus-5     200.8k   15m 39s  ✓ Done. Both files written, 16 tests…
 build:email-services      ✓  opus-5     254.4k   18m 18s  ✓ Files written, clippy clean on both…
 build:auth-adapters       ▸  opus-5     314.9k   25m 09s  > Bash cargo clippy --all-targets…
 build:switcher            ▸  opus-5     299.7k   25m 09s  > Read src/ui/components/switcher.rs
 build:shell-dashboard     ▸  opus-5     251.4k   25m 09s  > Bash for i in $(seq 1 9); do if…
```

`✓` finished, `▸` running. Elapsed time counts up while an agent is in flight.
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

Thinking is unwrapped from its signature blob, tool calls collapse to one line
(Bash shows its description and command, Read/Write/Edit the path, Edit a short
diff), results truncate to 8 lines with a count, errors are red. Each agent keeps a
stable colour so interleaved output stays readable. It follows the tail live.

| Key | |
|---|---|
| `j` `k` `↑` `↓` | scroll (pauses follow) |
| `PgUp` `PgDn` | page |
| `g` `G` | top / bottom |
| `f` | follow on/off |
| `t` | thinking on/off |
| `r` | tool results on/off |
| `a` | cycle to a single agent |
| `w` | wrap tight / full width |
| `q` | back |

## Other modes

```sh
wfwatch --list --all        # one line per workflow, no TUI
wfwatch --print             # format and follow the newest workflow to stdout
wfwatch --all               # start on the all-projects workflow list
wfwatch path/to/wf_abc123   # skip the pickers
```

`--print` is the drop-in for `tail -f`, colour and all, and pipes fine.

## Where it reads from

Nothing is written; every file is opened read-only.

```
~/.claude/projects/<project-slug>/<session-id>/
  subagents/workflows/<wf-id>/agent-<id>.jsonl   the per-agent event logs
  workflows/<wf-id>.json                          labels, phases, state, tokens
```

The agent logs carry only a hex `agentId`. The labels (`build:switcher`), the phase
grouping, per-agent token counts and run state all live in the workflow's run-state
file, so `wfwatch` reads both and joins them on the id. An agent with a log but no
run-state entry still appears, under an `other` group — nothing is hidden.

This is all undocumented internal layout, so a Claude Code update could move it.
`wfwatch` degrades rather than crashes: no run-state file just means hex ids instead
of labels.

## Licence

MIT
