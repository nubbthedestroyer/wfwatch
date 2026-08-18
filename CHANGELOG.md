# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## Unreleased

## 1.0.0

First public release.

### Added

- `pipx` / `uv tool` / `pip` installability: the tool is now the single module
  `wfwatch.py` with a `wfwatch` console script, alongside the original
  copy-one-file-onto-your-PATH install.
- `--version`.
- `--json`, machine-readable workflow listings for scripting.
- `--projects-dir` and support for `CLAUDE_CONFIG_DIR`, so a non-default Claude Code
  configuration directory works.
- `--color auto|always|never`, honouring `NO_COLOR` and whether stdout is a terminal.
- `--no-follow`, so `--print` dumps what exists and exits instead of following.
- `--tail N`, to start from the last N events instead of replaying all history.
- `--max-events`, bounding memory on very long workflows.
- `/` search in the log view, with `n` / `N` to step between matches.
- `--agent`, restricting `--print` to a single agent by label or id prefix. A value
  that matches no agent is an error listing the ones that exist, not an empty stream.
- A test suite (stdlib `unittest`, no dependencies) and CI across Python 3.10–3.13 on
  Linux and macOS.

### Fixed

- Events from different agents are now merged in true chronological order. They were
  sorted on the `HH:MM:SS` slice of the timestamp, which interleaved wrongly across a
  midnight boundary or across days.
- Timestamps are shown in local time. They were the raw UTC field from the log.
- Scanning no longer crashes when a log file or session directory disappears while it
  is being scanned — a race that a running workflow can hit.
- The agent list no longer leaves the cursor on a phase heading, or off the end of the
  list, when the list is rebuilt underneath it.
- The log view can no longer be scrolled into empty space past the last line.
- A pathologically long single line in a tool result no longer stalls rendering.
- `--print` and `--list` no longer traceback on `SIGINT` or on a closed pipe
  (`wfwatch --print | head`).
- `--list` and `--print` work on systems with no `curses` module, and the TUI now
  explains itself instead of failing to import.
- Agents whose ids share a first-8-character prefix are no longer conflated.
- The head of each log line keeps its column padding, so agent names shorter than the
  widest one no longer knock the rest of the line out of alignment.
- Terminal escape sequences and other control characters in log content are stripped
  before display. A tool that printed them could previously repaint your terminal
  through `--print`.
- `--tail 0` shows only what arrives next, rather than the entire history.
- Starting the full-screen view where curses cannot run — a cron job, a pipe, a
  container with no `TERM` — now prints one line of explanation instead of a traceback.
  `wfwatch > out.txt` in particular is refused rather than painting escape sequences
  into the file.
- The agent list no longer crashes the whole tool when the run state writes `startedAt`
  as an ISO-8601 timestamp, or a token count or duration as a string. Both encodings
  are read; anything unreadable leaves the column blank.
- Text is measured in terminal columns rather than characters, so CJK and emoji in a
  log no longer overrun the width, misalign every column, or wrap off the screen.
- An agent label longer than the name column is cut to it, instead of shoving the rest
  of the line out of alignment with the body underneath.
- Labels are picked up as they appear. A live workflow writes its logs before its run
  state, so agents used to stay hex ids for the rest of the session; the log view and
  `--print` now both notice when the run state lands.
- An event with an unreadable timestamp stays beside the events it was written next
  to, rather than sorting to 1970 at the top of the screen.
- `--print` no longer dies on a terminal whose encoding cannot represent the glyphs it
  draws with, such as a legacy `ISO8859-1` locale.
- A workflow directory copied somewhere flat no longer raises `IndexError` when
  wfwatch looks for the run state that would sit above it.

### Changed

- The event buffer and rendered-line cache are incremental, so a long-running workflow
  no longer re-renders its entire history on every poll.
- Workflow scanning caches the per-log project lookup and the per-agent activity
  summaries, so the 2-second picker refresh no longer re-reads every log in every
  project on every pass.
