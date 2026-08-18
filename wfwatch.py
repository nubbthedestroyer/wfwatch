#!/usr/bin/env python3
"""wfwatch — pick a Claude Code workflow and watch its subagents in readable form.

No dependencies; stdlib curses only. Nothing is ever written to your Claude Code data.

  wfwatch                 picker for the project matching $PWD, then live view
  wfwatch --all           picker across every project under ~/.claude/projects
  wfwatch --print [DIR]   no TUI: format the merged stream to stdout and follow
  wfwatch --list [--json] list the workflows and exit
  wfwatch DIR             skip the picker, watch that workflow

Keys in the live view:
  q / esc  back to picker      j k ↑ ↓   scroll        PgUp PgDn  page
  g / G    top / bottom        f         follow on/off
  t        thinking on/off     r         tool results on/off
  a        cycle agent filter  w         wrap width tight/full
  /        search              n / N     next / previous match
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import sys
import textwrap
import time
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__version__ = "1.0.0"

# curses is absent on Windows and on stripped-down Python builds. It is only needed
# for the TUI, so it is imported defensively and --list/--print keep working without it.
try:
    import curses
except ImportError:  # pragma: no cover - platform dependent
    curses = None  # type: ignore[assignment]

POLL = 0.4              # seconds between file polls
RESULT_LINES = 8        # tool_result lines shown before truncation
ACTIVE_SECS = 120       # an agent touched more recently than this counts as running
MAX_BODY_CHARS = 2000   # a single body line longer than this is clipped before wrapping
MAX_BODY_LINES = 500    # …and an event body longer than this is cut short
MAX_EVENTS = 100_000    # retained events before the oldest are dropped
MAX_PARTIAL = 8 << 20   # a "line" still unterminated after this many bytes is abandoned
TAIL_WINDOW = 4 << 20   # bytes read back per log when --tail is given

# Text attributes. These exist as plain ints in curses without a terminal, but the
# module has to import on machines with no curses at all, so they are mirrored here.
if curses is not None:  # pragma: no branch
    A_BOLD, A_DIM = curses.A_BOLD, curses.A_DIM
    A_REVERSE, A_UNDERLINE = curses.A_REVERSE, curses.A_UNDERLINE
else:  # pragma: no cover - platform dependent
    A_BOLD = A_DIM = A_REVERSE = A_UNDERLINE = 0

# ── colour pairs ────────────────────────────────────────────────────────────
C_DIM, C_TEXT, C_TOOL, C_RESULT, C_ERR, C_HEAD, C_BAR, C_OK = range(1, 9)
AGENT_PAIR_BASE = 20
N_AGENT_COLORS = 6

_colors_ready = False


def init_colors() -> None:
    """Set up the colour pairs. Safe to call on a terminal that has no colour."""
    global _colors_ready
    assert curses is not None
    try:
        curses.start_color()
        curses.use_default_colors()
    except curses.error:  # pragma: no cover - monochrome terminal
        return
    agent_colors = [curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW,
                    curses.COLOR_MAGENTA, curses.COLOR_BLUE, curses.COLOR_RED]
    try:
        curses.init_pair(C_DIM, curses.COLOR_WHITE, -1)
        curses.init_pair(C_TEXT, curses.COLOR_WHITE, -1)
        curses.init_pair(C_TOOL, curses.COLOR_CYAN, -1)
        curses.init_pair(C_RESULT, curses.COLOR_BLUE, -1)
        curses.init_pair(C_ERR, curses.COLOR_RED, -1)
        curses.init_pair(C_HEAD, curses.COLOR_YELLOW, -1)
        curses.init_pair(C_BAR, curses.COLOR_BLACK, curses.COLOR_CYAN)
        curses.init_pair(C_OK, curses.COLOR_GREEN, -1)
        for i, col in enumerate(agent_colors):
            curses.init_pair(AGENT_PAIR_BASE + i, col, -1)
    except curses.error:  # pragma: no cover - too few colour pairs
        return
    _colors_ready = True


def attr(pair: int, extra: int = 0) -> int:
    """A curses attribute, or a bare 0 when there is no initialised screen.

    Every screen-facing function goes through this rather than curses.color_pair,
    which raises unless curses has been initialised — that is what keeps render()
    callable from a test process with no terminal.
    """
    if not _colors_ready or curses is None:
        return extra
    return curses.color_pair(pair) | extra


# ── display width ───────────────────────────────────────────────────────────
# A terminal column is not a character: CJK and emoji occupy two, combining marks
# occupy none. Everything that cuts or pads a line measures in columns, or a log
# with Japanese in it pushes every column out of line and wraps off the screen.
def dwidth(s: str) -> int:
    if s.isascii():                       # the overwhelmingly common case
        return len(s)
    w = 0
    for ch in s:
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def dcut(s: str, n: int) -> str:
    """The longest prefix of s that fits in n columns."""
    if n <= 0:
        return ""
    if s.isascii():
        return s[:n]
    out: list[str] = []
    w = 0
    for ch in s:
        cw = 0 if unicodedata.combining(ch) else (
            2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1)
        if w + cw > n:
            break
        out.append(ch)
        w += cw
    return "".join(out)


def dpad(s: str, n: int) -> str:
    """s, padded with spaces to n columns (never truncated)."""
    return s + " " * max(0, n - dwidth(s))


def put(win: Any, y: int, x: int, text: str, a: int = 0) -> None:
    """Write one line, clipped to the window; never raises at the last cell."""
    assert curses is not None
    h, w = win.getmaxyx()
    if y < 0 or y >= h or x >= w or h == 0 or w == 0:
        return
    room = w - x - 1 if y == h - 1 else w - x   # last row: leave the corner alone
    if room <= 0:
        return
    try:  # noqa: SIM105 - a context manager here costs a call per drawn row
        win.addnstr(y, x, dcut(text, room), room, a)
    except curses.error:
        pass


def agent_attr(agent_id: str) -> int:
    idx = sum(ord(c) for c in agent_id) % N_AGENT_COLORS
    return attr(AGENT_PAIR_BASE + idx, A_BOLD)


# ── where the logs live ─────────────────────────────────────────────────────
def default_projects_dir() -> Path:
    """~/.claude/projects, or the same under CLAUDE_CONFIG_DIR when that is set."""
    env = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    if env:
        # CLAUDE_CONFIG_DIR may list several directories; the first wins, as in Claude Code.
        first = env.split(",")[0].strip()
        if first:
            return Path(first).expanduser() / "projects"
    return Path.home() / ".claude" / "projects"


def slugify(path: str | Path) -> str:
    """The project directory name Claude Code derives from a working directory.

    Every character that is not a letter or digit becomes a dash, so
    /Users/me/repos/app/.claude/wt -> -Users-me-repos-app--claude-wt
    """
    return "".join(c if c.isalnum() else "-" for c in str(path))


def project_roots(projects: Path, all_projects: bool) -> list[Path]:
    """The per-project directories to scan, newest-relevant first.

    Without --all this is the directory for $PWD. Claude Code keys a project on the
    directory it was started in, so a run from a subdirectory is matched by walking
    up; if nothing matches at all, every project is scanned rather than showing an
    empty screen.
    """
    try:
        every = sorted(p for p in projects.iterdir() if p.is_dir())
    except OSError:
        return []
    if all_projects:
        return every
    here = Path.cwd()
    for candidate in [here, *here.parents]:
        d = projects / slugify(candidate)
        if d.is_dir():
            return [d]
    return every


# ── workflow run state (labels, phases, per-agent status) ───────────────────
# Written by the workflow runner to <session>/workflows/<wf_id>.json and updated
# live. It is the only place the agent LABELS ("build:switcher") exist — the
# per-agent jsonl logs know nothing but the hex agentId.
@dataclass
class RunState:
    name: str = ""
    status: str = ""
    phases: list[str] = field(default_factory=list)
    agents: list[dict[str, Any]] = field(default_factory=list)   # in workflow order
    by_id: dict[str, dict[str, Any]] = field(default_factory=dict)

    def entry(self, agent_id: str) -> dict[str, Any]:
        """The run-state entry for a log's agent id, matched exactly if possible.

        Log file names and run-state ids are the same hex string, but a truncated
        id from either side still resolves as long as it is unambiguous.
        """
        hit = self.by_id.get(agent_id)
        if hit is not None:
            return hit
        near = [e for i, e in self.by_id.items()
                if i.startswith(agent_id) or agent_id.startswith(i)]
        return near[0] if len(near) == 1 else {}

    def label(self, agent_id: str) -> str:
        return str(self.entry(agent_id).get("label", ""))


_state_cache: dict[Path, tuple[float, RunState]] = {}


def state_path(wf_dir: Path) -> Path:
    """…/<session>/subagents/workflows/<wf_id> -> …/<session>/workflows/<wf_id>.json

    A directory with no session above it (someone copied the logs somewhere flat)
    has no run state, and is answered with a path that will not exist.
    """
    parents = wf_dir.parents
    root = parents[2] if len(parents) > 2 else wf_dir
    return root / "workflows" / f"{wf_dir.name}.json"


def load_run_state(wf_dir: Path) -> RunState:
    """Read the run state, cached on mtime. An absent or broken file is not an error:
    a workflow that is still starting up has none, and then hex ids stand in for labels."""
    f = state_path(wf_dir)
    try:
        mtime = f.stat().st_mtime
    except OSError:
        return RunState()
    hit = _state_cache.get(wf_dir)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        raw = json.loads(f.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return RunState()
    if not isinstance(raw, dict):
        return RunState()
    st = RunState(name=str(raw.get("workflowName") or ""), status=str(raw.get("status") or ""))
    for e in raw.get("workflowProgress") or []:
        if not isinstance(e, dict):
            continue
        if e.get("type") == "workflow_phase":
            st.phases.append(str(e.get("title") or ""))
        elif e.get("type") == "workflow_agent":
            st.agents.append(e)
            aid = str(e.get("agentId") or "")
            if aid:
                st.by_id[aid] = e
    _state_cache[wf_dir] = (mtime, st)
    return st


STATE_GLYPH = {"done": "✓", "progress": "▸", "queued": "·", "error": "✗",
               "failed": "✗", "skipped": "-"}


def number(v: Any) -> float:
    """A number out of the run-state JSON, which is written by something else and
    may hold a string, a null or nothing at all where a number is expected."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def epoch_ms(v: Any) -> float:
    """A run-state instant in epoch milliseconds, 0.0 if it is not one.

    The field holds either epoch-ms (as a number or a numeric string) or an
    ISO-8601 timestamp depending on the writer, so both are accepted. Numbers are
    tried first: an ISO parse of "1786728948328" would be nonsense.
    """
    if isinstance(v, bool) or v is None:
        return 0.0
    direct = number(v)
    if direct:
        return direct
    sec = iso_epoch(str(v).strip()) if isinstance(v, str) and v.strip() else None
    return 0.0 if sec is None else sec * 1000


def fmt_tokens(n: Any) -> str:
    tokens = number(n)
    if tokens <= 0:
        return ""
    return f"{tokens / 1000:.1f}k" if tokens < 1_000_000 else f"{tokens / 1_000_000:.2f}M"


def fmt_dur(ms: Any) -> str:
    millis = number(ms)
    if millis <= 0:
        return ""
    sec = int(millis / 1000)
    return f"{sec // 60}m {sec % 60:02d}s" if sec >= 60 else f"{sec}s"


def display_names(agent_ids: Sequence[str], run: RunState) -> dict[str, str]:
    """Map every full agent id to what the screen calls it: its workflow label, or
    the shortest hex prefix that is unambiguous within this workflow."""
    n = 8
    while n < 40 and len({i[:n] for i in agent_ids}) < len(set(agent_ids)):
        n += 1
    return {i: (run.label(i) or i[:n]) for i in agent_ids}


# ── discovery ───────────────────────────────────────────────────────────────
@dataclass
class Workflow:
    path: Path
    project: str
    agents: int
    mtime: float
    running: int
    wf_name: str = ""
    wf_status: str = ""

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def state(self) -> str:
        if self.running and self.wf_status in ("", "running", "in_progress"):
            return f"{self.running} running"
        return self.wf_status or ("running" if self.running else "idle")

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.name,
            "name": self.wf_name or self.name,
            "path": str(self.path),
            "project": self.project,
            "agents": self.agents,
            "running": self.running,
            "status": self.wf_status or ("running" if self.running else "idle"),
            "modified": datetime.fromtimestamp(self.mtime, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
        }


_project_name_cache: dict[Path, str] = {}


def project_name(log: Path, fallback: str) -> str:
    """Real project directory name, read from the `cwd` field of the first event.

    A given log's cwd never changes, so this is cached — the picker rescans every
    couple of seconds and this is the only part of a scan that opens a file.
    """
    hit = _project_name_cache.get(log)
    if hit is not None:
        return hit
    name = fallback
    try:
        with log.open("r", encoding="utf-8", errors="replace") as fh:
            for _ in range(3):
                line = fh.readline()
                if not line:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                cwd = obj.get("cwd") if isinstance(obj, dict) else None
                if cwd:
                    name = Path(str(cwd)).name or fallback
                    break
    except OSError:
        return fallback
    _project_name_cache[log] = name
    return name


def agent_logs(wf_dir: Path) -> list[Path]:
    """The per-agent event logs, excluding the agent-<id>.meta.json sidecars."""
    try:
        return sorted(p for p in wf_dir.glob("agent-*.jsonl") if p.is_file())
    except OSError:
        return []


def scan_workflows(projects: Path, all_projects: bool) -> list[Workflow]:
    """Every workflow with at least one agent log, newest first.

    Files and whole sessions can vanish underneath this while a workflow is
    running or while Claude Code prunes old sessions, so every stat is guarded:
    a directory that disappears mid-scan is skipped, not fatal.
    """
    now = time.time()
    out: list[Workflow] = []
    for root in project_roots(projects, all_projects):
        try:
            candidates = sorted(root.glob("*/subagents/workflows/*"))
        except OSError:
            continue
        for wf in candidates:
            if not wf.is_dir():
                continue
            mtimes = []
            newest: Path | None = None
            newest_m = -1.0
            for f in agent_logs(wf):
                try:
                    m = f.stat().st_mtime
                except OSError:
                    continue
                mtimes.append(m)
                if m > newest_m:
                    newest, newest_m = f, m
            if not mtimes or newest is None:
                continue
            st = load_run_state(wf)
            out.append(Workflow(
                path=wf,
                project=project_name(newest, root.name.strip("-").split("-")[-1]),
                agents=len(mtimes),
                mtime=max(mtimes),
                running=sum(1 for m in mtimes if now - m < ACTIVE_SECS),
                wf_name=st.name,
                wf_status=st.status,
            ))
    out.sort(key=lambda w: w.mtime, reverse=True)
    return out


def resolve_workflow_dir(path: Path) -> Path:
    """Accept a workflow directory, or anything above exactly one of them.

    Pointing wfwatch at a session directory, or at the workflows directory, is a
    natural mistake; it is only ambiguous when several workflows are below it.
    """
    if not path.is_dir():
        raise SystemExit(f"wfwatch: not a directory: {path}")
    if agent_logs(path):
        return path
    found = sorted({p.parent for p in path.glob("**/agent-*.jsonl")})
    if len(found) == 1:
        return found[0]
    if not found:
        raise SystemExit(f"wfwatch: no agent logs under {path}")
    listing = "\n  ".join(str(p) for p in found[:10])
    more = f"\n  … and {len(found) - 10} more" if len(found) > 10 else ""
    raise SystemExit(f"wfwatch: {len(found)} workflows under {path}, pick one:\n  {listing}{more}")


def ago(ts: float, now: float | None = None) -> str:
    d = max(0, int((now if now is not None else time.time()) - ts))
    if d < 60:
        return f"{d}s ago"
    if d < 3600:
        return f"{d // 60}m ago"
    if d < 86400:
        return f"{d // 3600}h ago"
    return f"{d // 86400}d ago"


# ── event formatting ────────────────────────────────────────────────────────
@dataclass
class Event:
    epoch: float                    # sort key; 0.0 when the log carries no usable time
    ts: str                         # HH:MM:SS, local time
    agent: str                      # full hex agent id
    kind: str                       # thinking | text | tool | result | user | error
    head: str
    body: list[str] = field(default_factory=list)


# Log content is whatever a tool printed, so it can contain escape sequences. They are
# stripped rather than handed to the terminal, which --print would otherwise obey.
_CONTROL = {c: None for c in range(32) if c != 9}
_CONTROL[127] = None


def clean(s: str) -> str:
    return s.expandtabs(4).translate(_CONTROL)


def iso_epoch(text: str) -> float | None:
    """ISO-8601 -> epoch seconds, or None if it is not one.

    3.10's fromisoformat rejects a trailing Z, so that is translated first.
    """
    text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def parse_ts(raw: str) -> tuple[float, str]:
    """ISO-8601 timestamp -> (epoch seconds, local HH:MM:SS).

    Ordering has to be on the full instant: the display slice alone puts an event
    logged at 23:59 after one logged at 00:01 the next day.
    """
    if not raw:
        return (0.0, "--:--:--")
    epoch = iso_epoch(raw)
    if epoch is None:
        return (0.0, raw[11:19] if len(raw) >= 19 else "--:--:--")
    return (epoch, time.strftime("%H:%M:%S", time.localtime(epoch)))


def _clip(s: str, n: int) -> str:
    """Collapse a value to one line of at most n columns."""
    return _fit(" ".join(str(s).split()), n)


def _fit(s: str, n: int) -> str:
    """Truncate to n columns, keeping runs of spaces — which are the column padding,
    so collapsing them would knock every short agent name out of line."""
    return s if dwidth(s) <= n else dcut(s, max(0, n - 1)) + "…"


def _body(lines: Iterable[str]) -> list[str]:
    """Sanitise, clip and cap the lines under an event.

    The clip matters: a tool result can be one multi-megabyte line, and wrapping
    that to the terminal width produces tens of thousands of display rows.
    """
    seq = list(lines)
    out: list[str] = []
    for line in seq[:MAX_BODY_LINES]:
        line = clean(line.rstrip())
        if len(line) > MAX_BODY_CHARS:
            line = line[:MAX_BODY_CHARS] + f"… (+{len(line) - MAX_BODY_CHARS} chars)"
        out.append(line)
    if len(seq) > MAX_BODY_LINES:
        out.append(f"… +{len(seq) - MAX_BODY_LINES} more lines")
    return out


def tool_summary(name: str, inp: dict[str, Any]) -> tuple[str, list[str]]:
    if name == "Bash":
        desc = str(inp.get("description") or "")
        cmd = str(inp.get("command", "")).rstrip().splitlines()
        head = f"Bash — {desc}" if desc else "Bash"
        return (clean(head), _body(cmd[:6] + (["…"] if len(cmd) > 6 else [])))
    if name in ("Read", "Write", "Edit", "NotebookEdit"):
        path = str(inp.get("file_path", ""))
        extra = ""
        if name == "Read" and (inp.get("offset") or inp.get("limit")):
            extra = f"  (offset {inp.get('offset', 0)}, limit {inp.get('limit', '-')})"
        body: list[str] = []
        if name == "Edit":
            old = str(inp.get("old_string", "")).splitlines()[:2]
            new = str(inp.get("new_string", "")).splitlines()[:2]
            body = [f"- {line}" for line in old] + [f"+ {line}" for line in new]
        if name == "Write":
            body = [f"{len(str(inp.get('content', '')).splitlines())} lines"]
        return (clean(f"{name} {path}{extra}"), _body(body))
    if name in ("Grep", "Glob"):
        return (clean(f"{name} {inp.get('pattern', '')}  {inp.get('path', '')}".rstrip()), [])
    if name in ("WebFetch", "WebSearch"):
        return (clean(f"{name} {inp.get('url') or inp.get('query') or ''}".rstrip()), [])
    return (clean(name), _body([_clip(json.dumps(inp, default=str), 400)]))


def parse_line(raw: str) -> list[Event]:
    """One JSONL line -> the events it displays as. Never raises on bad input."""
    try:
        obj = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(obj, dict):
        return []
    typ = obj.get("type")
    if typ == "attachment":
        return []
    agent = str(obj.get("agentId") or "?")
    epoch, ts = parse_ts(str(obj.get("timestamp") or ""))
    msg = obj.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    events: list[Event] = []

    if obj.get("isApiErrorMessage"):
        text = content if isinstance(content, str) else json.dumps(content, default=str)
        return [Event(epoch, ts, agent, "error", _clip(clean(str(text)), 300))]

    if isinstance(content, str):
        text = content.strip()
        if text:
            events.append(Event(epoch, ts, agent, "user", "prompt", _body(text.splitlines())))
        return events

    if not isinstance(content, list):
        return []

    for block in content:
        if not isinstance(block, dict):
            continue
        bt = block.get("type")
        if bt == "thinking":
            body = _body(str(block.get("thinking", "")).strip().splitlines())
            if any(line.strip() for line in body):
                events.append(Event(epoch, ts, agent, "thinking", "thinking", body))
        elif bt == "text":
            body = _body(str(block.get("text", "")).strip().splitlines())
            if any(line.strip() for line in body):
                events.append(Event(epoch, ts, agent, "text", "says", body))
        elif bt == "tool_use":
            head, body = tool_summary(str(block.get("name", "?")), block.get("input") or {})
            events.append(Event(epoch, ts, agent, "tool", head, body))
        elif bt == "tool_result":
            c = block.get("content")
            if isinstance(c, list):
                c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
            lines = str(c if c is not None else "").rstrip().splitlines()
            err = bool(block.get("is_error"))
            shown = lines[:RESULT_LINES]
            if len(lines) > RESULT_LINES:
                shown.append(f"… +{len(lines) - RESULT_LINES} more lines")
            events.append(Event(epoch, ts, agent, "error" if err else "result",
                                "error" if err else "result", _body(shown)))
    return events


KIND_MARK = {
    "thinking": ("~ ", C_DIM, A_DIM),
    "text": ("● ", C_TEXT, A_BOLD),
    "tool": ("> ", C_TOOL, 0),
    "result": ("  ", C_RESULT, A_DIM),
    "error": ("! ", C_ERR, A_BOLD),
    "user": ("< ", C_HEAD, 0),
}


def wrap(line: str, cols: int) -> list[str]:
    """Break one body line to a column budget.

    textwrap counts characters, so wide text overruns the terminal; but it also does
    the word-breaking that ASCII output wants, so it keeps the ASCII case. Wide text
    has no inter-word spaces to break on anyway, and is chunked greedily.
    """
    if line.isascii():
        return textwrap.wrap(line, cols, subsequent_indent="  ",
                             drop_whitespace=False, replace_whitespace=False) or [""]
    out: list[str] = []
    rest = line
    while rest:
        piece = dcut(rest, cols if not out else cols - 2)
        if not piece:
            break
        out.append(piece if not out else "  " + piece)
        rest = rest[len(piece):]
    return out or [""]


def render(ev: Event, width: int, names: dict[str, str] | None = None,
           namew: int = 8) -> list[tuple[str, int]]:
    """Event -> list of (text, curses attr) display lines."""
    mark, pair, extra = KIND_MARK.get(ev.kind, ("  ", C_TEXT, 0))
    a = attr(pair, extra)
    head_attr = agent_attr(ev.agent) if ev.kind in ("text", "tool", "thinking") else a
    # A label wider than the name column would shove the rest of the line out of
    # the alignment the body indent below assumes.
    who = _clip((names or {}).get(ev.agent) or ev.agent[:namew], namew)
    indent = " " * (9 + namew + 3)
    head = _clip(ev.head, max(10, width - len(indent)))
    out: list[tuple[str, int]] = [
        (_fit(f"{ev.ts} {dpad(who, namew)} {mark}{head}", width), head_attr)
    ]
    body_w = max(20, width - len(indent))
    for line in ev.body:
        if not line.strip():
            out.append(("", a))
            continue
        for piece in wrap(line, body_w):
            out.append((indent + piece, a))
    return out


# ── tailing ─────────────────────────────────────────────────────────────────
class Tailer:
    """Incremental reader over every agent log in one workflow directory.

    Each poll returns only what was appended since the last one, parsed and sorted
    into one chronological stream.
    """

    def __init__(self, wf_dir: Path, tail: int | None = None):
        self.dir = wf_dir
        self.tail = tail
        self.offsets: dict[Path, int] = {}
        self.partial: dict[Path, str] = {}
        self._seeked: set[Path] = set()
        self._last_epoch: dict[Path, float] = {}
        self._first = True

    def _start_offset(self, f: Path, size: int) -> int:
        """Where to begin reading a log we have not seen before."""
        if self.tail is None or not self._first:
            return 0
        off = max(0, size - TAIL_WINDOW)
        if off:
            self._seeked.add(f)
        return off

    def poll(self) -> list[Event]:
        batch: list[Event] = []
        for f in agent_logs(self.dir):
            last = self._last_epoch.get(f, 0.0)
            try:
                size = f.stat().st_size
            except OSError:
                continue
            if f not in self.offsets:
                self.offsets[f] = self._start_offset(f, size)
            off = self.offsets[f]
            if size < off:                       # truncated or rotated underneath us
                off = 0
                self.partial[f] = ""
            if size == off:
                continue
            try:
                with f.open("r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(off)
                    data = fh.read()
                    self.offsets[f] = fh.tell()
            except OSError:                      # deleted or unreadable mid-poll
                continue
            data = self.partial.get(f, "") + data
            lines = data.split("\n")
            rest = lines.pop()
            # A line still unterminated after MAX_PARTIAL bytes is not a line.
            self.partial[f] = rest if len(rest) < MAX_PARTIAL else ""
            if f in self._seeked:                # a mid-file seek lands inside a line
                self._seeked.discard(f)
                lines = lines[1:]
            for raw in lines:
                if not raw.strip():
                    continue
                for ev in parse_line(raw):
                    if ev.epoch:
                        last = ev.epoch
                    else:
                        ev.epoch = last   # an untimed event belongs where it was written,
                    batch.append(ev)      # not at the front of the stream
            self._last_epoch[f] = last
        # sort() is stable, and the append order is (filename, line), so events sharing
        # an instant keep the order their file had.
        batch.sort(key=lambda e: e.epoch)
        if self.tail is not None and self._first and len(batch) > self.tail:
            batch = batch[len(batch) - self.tail:]   # not batch[-tail:]: --tail 0 keeps none
        self._first = False
        return batch

    def agents(self) -> list[str]:
        return sorted(f.name[len("agent-"):-len(".jsonl")] for f in agent_logs(self.dir))


# ── picker screen ───────────────────────────────────────────────────────────
def picker(stdscr: Any, projects: Path, all_projects: bool) -> Path | None:
    sel = 0
    top = 0
    selected: Path | None = None
    last_scan = 0.0
    wfs: list[Workflow] = []
    stdscr.nodelay(True)
    while True:
        if time.time() - last_scan > 2:
            wfs = scan_workflows(projects, all_projects)
            last_scan = time.time()
            # Keep the highlight on the workflow it was on, not on a row number.
            if selected is not None:
                sel = next((i for i, w in enumerate(wfs) if w.path == selected),
                           min(sel, len(wfs) - 1))
            sel = max(0, min(sel, len(wfs) - 1))
            selected = wfs[sel].path if wfs else None
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        title = " workflows " + ("(all projects)" if all_projects else "(this project)")
        put(stdscr, 0, 0, title.ljust(w), attr(C_BAR))
        if not wfs:
            put(stdscr, 2, 2, "no workflow logs found — press A for all projects, q to quit")
            put(stdscr, 3, 2, f"looking in {projects}", attr(C_DIM))
        rows = max(1, h - 3)
        top = max(0, min(top, sel, len(wfs) - rows)) if len(wfs) > rows else 0
        top = max(top, sel - rows + 1)
        for i, wf in enumerate(wfs[top: top + rows]):
            y = i + 2
            line = (f"{dpad(_clip(wf.wf_name or wf.name, 24), 24)} {wf.agents:>2} agents  "
                    f"{wf.state:<12} {ago(wf.mtime):<9} {wf.project}")
            a = A_REVERSE if i + top == sel else (attr(C_OK) if wf.running else attr(C_DIM))
            put(stdscr, y, 1, line.ljust(max(0, w - 2)), a)
        put(stdscr, h - 1, 0,
            " ↑↓ select   enter watch   A all projects   r refresh   q quit".ljust(w),
            attr(C_BAR))
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == -1:
            time.sleep(0.1)
            continue
        if ch in (ord("q"), 27):
            return None
        if ch in (curses.KEY_DOWN, ord("j")) and wfs:
            sel = min(sel + 1, len(wfs) - 1)
        elif ch in (curses.KEY_UP, ord("k")) and wfs:
            sel = max(sel - 1, 0)
        elif ch == ord("A"):
            all_projects = not all_projects
            last_scan = 0.0
            sel, selected = 0, None
        elif ch == ord("r"):
            last_scan = 0.0
        elif ch in (curses.KEY_ENTER, 10, 13) and wfs:
            return wfs[sel].path
        if wfs:
            selected = wfs[max(0, min(sel, len(wfs) - 1))].path


# ── agent picker screen ─────────────────────────────────────────────────────
@dataclass
class AgentRow:
    agent_id: str
    mtime: float
    size: int
    last: str          # one-line summary of the most recent event


_summary_cache: dict[Path, tuple[float, str]] = {}


def last_event_summary(log: Path) -> str:
    """Cheap 'what is it doing' line, from the tail of the log.

    Prefers the most recent tool call or spoken text — 'result' on its own
    says nothing about what the agent is up to. Cached on mtime, because the
    agent list refreshes on a timer and this reads the tail of every log.
    """
    try:
        st = log.stat()
    except OSError:
        return ""
    hit = _summary_cache.get(log)
    if hit and hit[0] == st.st_mtime:
        return hit[1]
    try:
        with log.open("rb") as fh:
            fh.seek(max(0, st.st_size - 32768))
            chunk = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""

    fallback = ""
    answer = ""
    for raw in reversed(chunk.split("\n")):
        if not raw.strip():
            continue
        for ev in reversed(parse_line(raw)):
            mark = KIND_MARK.get(ev.kind, ("  ",))[0]
            head = ev.head
            if ev.kind in ("result", "error", "user") and ev.body:
                head = f"{head}: {ev.body[0].strip()}"
            elif ev.kind == "thinking" and ev.body:
                head = ev.body[0].strip()
            line = f"{mark}{head}"
            if ev.kind in ("tool", "text"):
                answer = line
                break
            fallback = fallback or line
        if answer:
            break
    answer = answer or fallback
    _summary_cache[log] = (st.st_mtime, answer)
    return answer


def agent_rows(wf_dir: Path) -> list[AgentRow]:
    rows: list[AgentRow] = []
    for f in agent_logs(wf_dir):
        agent_id = f.name[len("agent-"):-len(".jsonl")]
        try:
            st = f.stat()
        except OSError:
            continue
        rows.append(AgentRow(agent_id, st.st_mtime, st.st_size, last_event_summary(f)))
    return rows


BACK = object()   # distinct from None, which means "all agents"


def agent_entries(wf_dir: Path) -> tuple[RunState, list[tuple[str, Any]]]:
    """The agent list: ("all"|"phase"|"agent", payload) in the workflow's own order.

    Agents with a log but no run-state entry are listed under "other" so that a
    workflow whose state file is missing or stale still shows everything it has.
    """
    state = load_run_state(wf_dir)
    by_id = {r.agent_id: r for r in agent_rows(wf_dir)}
    items: list[tuple[str, Any]] = [("all", None)]
    seen: set[str] = set()
    phase = None
    for e in state.agents:
        aid = str(e.get("agentId") or "")
        row = by_id.get(aid) or next((r for i, r in by_id.items() if i.startswith(aid)), None)
        if row is None:
            continue
        if e.get("phaseTitle") and e["phaseTitle"] != phase:
            phase = e["phaseTitle"]
            items.append(("phase", phase))
        seen.add(row.agent_id)
        items.append(("agent", (e, row)))
    rest = [r for i, r in sorted(by_id.items()) if i not in seen]
    if rest:
        if seen:
            items.append(("phase", "other"))
        for r in sorted(rest, key=lambda r: r.mtime, reverse=True):
            items.append(("agent", ({}, r)))
    return state, items


def agent_picker(stdscr: Any, wf_dir: Path) -> Any:
    """Return BACK, None (watch every agent), or a full agent id."""
    sel = 0                # "all agents": the merged stream is the usual thing to want
    top = 0
    selected_id: str | None = None
    last_scan = 0.0
    state = RunState()
    entries: list[tuple[str, Any]] = []
    stdscr.nodelay(True)

    def selectable(idx: int) -> bool:
        return 0 <= idx < len(entries) and entries[idx][0] != "phase"

    def step(idx: int, delta: int) -> int:
        n = len(entries)
        j = idx + delta
        while 0 <= j < n and entries[j][0] == "phase":
            j += delta
        return j if 0 <= j < n else idx

    while True:
        if time.time() - last_scan > 3:
            state, entries = agent_entries(wf_dir)
            last_scan = time.time()
            # Follow the selected agent across a rebuild rather than the row number.
            if selected_id is not None:
                found = next((i for i, (k, p) in enumerate(entries)
                              if k == "agent" and p[1].agent_id == selected_id), None)
                if found is not None:
                    sel = found
            sel = max(0, min(sel, len(entries) - 1))
            if not selectable(sel):
                sel = step(sel, 1) if sel < len(entries) - 1 else step(sel, -1)
            if not selectable(sel):
                sel = 0
            selected_id = entries[sel][1][1].agent_id if selectable(sel) and \
                entries[sel][0] == "agent" else None

        now = time.time()
        h, w = stdscr.getmaxyx()
        stdscr.erase()
        n_agents = sum(1 for k, _ in entries if k == "agent")
        head = f" {state.name or wf_dir.name}   {wf_dir.name}   {n_agents} agents"
        if state.status:
            head += f"   {state.status}"
        put(stdscr, 0, 0, head.ljust(w), attr(C_BAR))
        put(stdscr, 1, 1,
            f"{'Agent':<26}{'':3}{'Model':<9}{'Tokens':>8}  {'Time':>8}  last activity",
            attr(C_DIM, A_UNDERLINE))

        rows = max(1, h - 3)
        top = max(0, min(top, sel, len(entries) - rows)) if len(entries) > rows else 0
        top = max(top, sel - rows + 1)
        for i, (kind, payload) in enumerate(entries[top: top + rows]):
            y = i + 2
            if kind == "all":
                line = f"{'all agents':<26}{'':3}{'':9}{'':8}  {'':8}  merged, interleaved"
                a = attr(C_TEXT, A_BOLD)
            elif kind == "phase":
                line = f"{payload}"
                a = attr(C_HEAD, A_BOLD)
            else:
                e, r = payload
                live = now - r.mtime < ACTIVE_SECS
                st_name = e.get("state") or ("progress" if live else "")
                glyph = STATE_GLYPH.get(st_name, " ")
                name = e.get("label") or r.agent_id[:12]
                model = str(e.get("model") or "").replace("claude-", "")
                # the run state's own view of the agent beats re-deriving one
                # from the log tail, and is what the Claude UI shows
                if e.get("state") == "done" and e.get("resultPreview"):
                    preview = str(e["resultPreview"]).strip().splitlines()
                    last = "✓ " + (preview[0] if preview else "")
                elif e.get("lastToolName"):
                    last = f"> {e['lastToolName']} {e.get('lastToolSummary', '')}"
                else:
                    last = r.last
                dur = number(e.get("durationMs"))   # a duration, never a timestamp
                started = epoch_ms(e.get("startedAt"))
                if not dur and started:
                    dur = now * 1000 - started
                line = (f"{dpad(_clip(name, 26), 26)}{glyph:<3}{model:<9}"
                        f"{fmt_tokens(e.get('tokens')):>8}  {fmt_dur(dur):>8}  "
                        f"{_clip(clean(last), max(10, w - 62))}")
                if st_name == "done":
                    a = attr(C_OK)
                elif st_name in ("error", "failed"):
                    a = attr(C_ERR)
                elif live:
                    a = agent_attr(r.agent_id)
                else:
                    a = attr(C_DIM)
            if i + top == sel:
                a = A_REVERSE
            put(stdscr, y, 1, line.ljust(max(0, w - 2)), a)

        put(stdscr, h - 1, 0,
            " ↑↓ select   enter watch   r refresh   q back to workflows ".ljust(w), attr(C_BAR))
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == -1:
            time.sleep(0.1)
            continue
        if ch in (ord("q"), 27, curses.KEY_LEFT):
            return BACK
        if ch in (curses.KEY_DOWN, ord("j")):
            sel = step(sel, 1)
        elif ch in (curses.KEY_UP, ord("k")):
            sel = step(sel, -1)
        elif ch == ord("r"):
            last_scan = 0.0
        elif ch in (curses.KEY_ENTER, 10, 13, curses.KEY_RIGHT) and entries:
            kind, payload = entries[sel]
            if kind == "all":
                return None
            if kind == "agent":
                return payload[1].agent_id
        if selectable(sel) and entries[sel][0] == "agent":
            selected_id = entries[sel][1][1].agent_id


# ── watch screen ────────────────────────────────────────────────────────────
def read_query(stdscr: Any, prompt: str) -> str:
    """A one-line prompt on the status row. Returns "" if cancelled."""
    assert curses is not None
    buf = ""
    h, w = stdscr.getmaxyx()
    stdscr.nodelay(False)
    with contextlib.suppress(curses.error):  # a terminal may have no cursor
        curses.curs_set(1)
    try:
        while True:
            put(stdscr, h - 1, 0, (prompt + buf).ljust(w), attr(C_BAR))
            stdscr.refresh()
            ch = stdscr.getch()
            if ch in (10, 13, curses.KEY_ENTER):
                return buf
            if ch == 27:
                return ""
            if ch in (curses.KEY_BACKSPACE, 127, 8):
                buf = buf[:-1]
            elif 32 <= ch < 127:
                buf += chr(ch)
    finally:
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        stdscr.nodelay(True)


def watch(stdscr: Any, wf_dir: Path, agent_filter: str | None = None,
          tail: int | None = None, max_events: int = MAX_EVENTS) -> None:
    assert curses is not None
    tail_reader = Tailer(wf_dir, tail)
    run = load_run_state(wf_dir)
    names = display_names(tail_reader.agents(), run)
    namew = min(24, max([8] + [dwidth(v) for v in names.values()]))
    events: list[Event] = []
    follow = True
    show_thinking = True
    show_results = True
    tight = True
    top = 0
    search = ""
    stdscr.nodelay(True)
    last_poll = 0.0
    lines: list[tuple[str, int]] = []
    rendered = 0                  # how many of `events` are already in `lines`
    dirty = True
    dropped = 0
    last_key: tuple[Any, ...] = ()

    def visible(ev: Event) -> bool:
        if agent_filter and ev.agent != agent_filter:
            return False
        if not show_thinking and ev.kind == "thinking":
            return False
        return not (not show_results and ev.kind == "result")

    while True:
        h, w = stdscr.getmaxyx()
        view = max(1, h - 2)          # rows between the header bar and the status bar
        width = min(w - 1, 110) if tight else w - 1
        key = (width, show_thinking, show_results, agent_filter, namew)
        if key != last_key:           # a re-wrap or a filter change invalidates the cache
            last_key = key
            dirty = True

        if time.time() - last_poll > POLL:
            new = tail_reader.poll()
            last_poll = time.time()
            # A live workflow writes its run state after its logs, so labels and the
            # workflow name arrive mid-session. load_run_state is mtime-cached, so this
            # is one stat per poll, and the compare keeps the re-wrap rare.
            run = load_run_state(wf_dir)
            fresh = display_names(tail_reader.agents(), run)
            if fresh != names:
                names = fresh
                namew = min(24, max([8] + [dwidth(v) for v in names.values()]))
                dirty = True
            if new:
                events.extend(new)
                if len(events) > max_events:     # bound the memory of a very long run
                    cut = len(events) - int(max_events * 0.8)
                    del events[:cut]
                    dropped += cut
                    dirty = True
                if not dirty:
                    for ev in events[rendered:]:
                        if visible(ev):
                            lines.extend(render(ev, width, names, namew))
                    rendered = len(events)
                    if follow:
                        top = max(0, len(lines) - view)

        if dirty:
            lines = []
            for ev in events:
                if visible(ev):
                    lines.extend(render(ev, width, names, namew))
            rendered = len(events)
            dirty = False
            if follow:
                top = max(0, len(lines) - view)

        top = max(0, min(top, max(0, len(lines) - view)))
        stdscr.erase()
        shown = names.get(agent_filter or "", agent_filter) if agent_filter else "all agents"
        head = (f" {run.name or wf_dir.name}   {len(names)} agents   "
                f"{len(events) + dropped} events   showing: {shown} ")
        if search:
            head += f"  /{search} "
        put(stdscr, 0, 0, head.ljust(w), attr(C_BAR))
        needle = search.lower()
        for row, (text, a) in enumerate(lines[top: top + view]):
            if needle and needle in text.lower():
                a = A_REVERSE
            put(stdscr, row + 1, 0, text, a)
        status = (f" {'FOLLOW' if follow else 'paused'} "
                  f"| think:{'on' if show_thinking else 'off'} "
                  f"results:{'on' if show_results else 'off'} "
                  f"| j/k g/G f t r a / n  q back ")
        put(stdscr, h - 1, 0, status.ljust(w), attr(C_BAR))
        stdscr.refresh()

        ch = stdscr.getch()
        if ch == -1:
            time.sleep(0.05)
            continue
        page = max(1, h - 4)
        if ch in (ord("q"), 27):
            return
        elif ch == curses.KEY_RESIZE:
            dirty = True
        elif ch in (curses.KEY_DOWN, ord("j")):
            top += 1
            follow = False
        elif ch in (curses.KEY_UP, ord("k")):
            top -= 1
            follow = False
        elif ch in (curses.KEY_NPAGE, ord(" ")):
            top += page
            follow = False
        elif ch == curses.KEY_PPAGE:
            top -= page
            follow = False
        elif ch in (ord("g"), curses.KEY_HOME):
            top = 0
            follow = False
        elif ch in (ord("G"), curses.KEY_END):
            follow = True
            top = max(0, len(lines) - view)
        elif ch == ord("f"):
            follow = not follow
            if follow:
                top = max(0, len(lines) - view)
        elif ch == ord("t"):
            show_thinking = not show_thinking
        elif ch == ord("r"):
            show_results = not show_results
        elif ch == ord("w"):
            tight = not tight
        elif ch == ord("/"):
            search = read_query(stdscr, "/")
            if search:
                follow = False
                top = next((i for i, (t, _) in enumerate(lines) if search.lower() in t.lower()),
                           top)
        elif ch in (ord("n"), ord("N")) and search:
            follow = False
            needle = search.lower()
            hits = [i for i, (t, _) in enumerate(lines) if needle in t.lower()]
            if hits:
                later = [i for i in hits if i > top] if ch == ord("n") else \
                        [i for i in hits if i < top]
                top = (later[0] if ch == ord("n") else later[-1]) if later else \
                      (hits[0] if ch == ord("n") else hits[-1])
        elif ch == ord("a"):
            ordered = [i for i in (str(e.get("agentId") or "") for e in run.agents) if i in names]
            ordered += [a for a in names if a not in ordered]
            opts: list[str | None] = [None, *ordered]
            cur = opts.index(agent_filter) if agent_filter in opts else 0
            agent_filter = opts[(cur + 1) % len(opts)]


def tui(stdscr: Any, projects: Path, start_dir: Path | None, all_projects: bool,
        tail: int | None, max_events: int) -> None:
    assert curses is not None
    with contextlib.suppress(curses.error):
        curses.curs_set(0)
    init_colors()
    while True:
        if start_dir:
            wf = start_dir
        else:
            picked = picker(stdscr, projects, all_projects)
            if picked is None:
                return
            wf = picked
        while True:                      # agent picker for this workflow
            who = agent_picker(stdscr, wf)
            if who is BACK:
                break
            watch(stdscr, wf, who, tail, max_events)
        if start_dir:                    # launched straight at a workflow: q quits
            return


# ── plain printing mode ─────────────────────────────────────────────────────
ANSI = {"thinking": "\033[2;37m", "text": "\033[1m", "tool": "\033[36m",
        "result": "\033[2;34m", "error": "\033[1;31m", "user": "\033[33m"}


def is_tty(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):   # a detached, closed or substituted stream
        return False


def want_color(choice: str, stream: Any) -> bool:
    """--color, then NO_COLOR, then whether the stream is a terminal."""
    if choice == "always":
        return True
    if choice == "never":
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM", "") == "dumb":
        return False
    return is_tty(stream)


def match_agents(wanted: str, names: dict[str, str]) -> set[str]:
    """The agent ids a --agent value names — by label, or by any id prefix.

    An unmatched filter is an error rather than an empty stream: silence is what a
    working filter and a typo look like from the outside, and they should not.
    """
    hits = {i for i, n in names.items() if n == wanted or i.startswith(wanted)}
    if not hits:
        listing = ", ".join(sorted(names.values())) or "none"
        raise SystemExit(f"wfwatch: no agent matching {wanted!r} in this workflow\n"
                         f"         it has: {listing}")
    return hits


def print_mode(wf_dir: Path, color: bool, follow: bool = True,
               agent_filter: str | None = None, tail: int | None = None,
               out: Any = None) -> None:
    out = out if out is not None else sys.stdout
    # A legacy locale or a Windows codepage cannot encode the glyphs this tool draws
    # with. Mangling one character beats dying halfway through a stream.
    with contextlib.suppress(AttributeError, OSError, ValueError):
        out.reconfigure(errors="replace")
    tail_reader = Tailer(wf_dir, tail)
    run = load_run_state(wf_dir)
    names = display_names(tail_reader.agents(), run)
    namew = min(24, max([8] + [dwidth(v) for v in names.values()]))
    mark = {k: v[0] for k, v in KIND_MARK.items()}
    reset = "\033[0m" if color else ""
    wanted = match_agents(agent_filter, names) if agent_filter else None
    while True:
        if follow:                    # labels arrive after the logs they belong to
            fresh = display_names(tail_reader.agents(), load_run_state(wf_dir))
            if fresh != names:
                names = fresh
                namew = min(24, max([8] + [dwidth(v) for v in names.values()]))
        for ev in tail_reader.poll():
            if wanted is not None and ev.agent not in wanted:
                continue
            col = ANSI.get(ev.kind, "") if color else ""
            who = _clip(names.get(ev.agent, ev.agent[:namew]), namew)
            print(f"{col}{ev.ts} {dpad(who, namew)} {mark.get(ev.kind, '')}{ev.head}{reset}",
                  file=out)
            pad = " " * (9 + namew + 3)
            for line in ev.body:
                print(f"{col}{pad}{line}{reset}", file=out)
        out.flush()
        if not follow:
            return
        time.sleep(POLL)


# ── entry point ─────────────────────────────────────────────────────────────
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="wfwatch",
        description="Watch the subagents a Claude Code workflow spawns.",
        epilog="With no arguments it lists the workflows for the current project and "
               "opens the one you pick. Nothing is ever written to your Claude Code data.",
    )
    ap.add_argument("dir", nargs="?",
                    help="workflow directory (or anything above exactly one), skipping the picker")
    ap.add_argument("--all", action="store_true", help="cover every project, not just this one")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--print", dest="plain", action="store_true",
                      help="no TUI: format the merged stream to stdout and follow it")
    mode.add_argument("--list", action="store_true", help="list the workflows and exit")
    ap.add_argument("--json", action="store_true", help="with --list, emit JSON")
    ap.add_argument("--agent", metavar="ID_OR_LABEL",
                    help="with --print, restrict the stream to one agent")
    ap.add_argument("--no-follow", dest="follow", action="store_false",
                    help="with --print, stop at the end of what exists instead of following")
    ap.add_argument("--tail", type=int, metavar="N",
                    help="start from the last N events instead of replaying all history")
    ap.add_argument("--max-events", type=int, default=MAX_EVENTS, metavar="N",
                    help=f"events held in memory before the oldest are dropped "
                         f"(default {MAX_EVENTS})")
    ap.add_argument("--color", choices=("auto", "always", "never"), default="auto",
                    help="colour in --print output (default auto)")
    ap.add_argument("--projects-dir", metavar="PATH", type=Path,
                    help="where the Claude Code projects live "
                         "(default $CLAUDE_CONFIG_DIR/projects or ~/.claude/projects)")
    ap.add_argument("-V", "--version", action="version", version=f"wfwatch {__version__}")
    return ap


def newest_workflow(projects: Path, all_projects: bool) -> Path:
    wfs = scan_workflows(projects, all_projects)
    if not wfs:
        raise SystemExit(no_workflows_message(projects, all_projects))
    return wfs[0].path


def no_workflows_message(projects: Path, all_projects: bool) -> str:
    if not projects.is_dir():
        return (f"wfwatch: no Claude Code projects directory at {projects}\n"
                "         set CLAUDE_CONFIG_DIR or pass --projects-dir if it lives elsewhere")
    where = "any project" if all_projects else f"this project ({Path.cwd()})"
    hint = "" if all_projects else "\n         try --all to look across every project"
    return (f"wfwatch: no workflow logs found for {where}\n"
            f"         looked under {projects}{hint}")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    projects = (args.projects_dir.expanduser() if args.projects_dir else default_projects_dir())

    if args.tail is not None and args.tail < 0:
        raise SystemExit("wfwatch: --tail takes a count of 0 or more")
    if args.max_events < 100:
        raise SystemExit("wfwatch: --max-events must be at least 100")
    if args.json and not args.list:
        raise SystemExit("wfwatch: --json only means something with --list")
    if args.agent and not args.plain:
        raise SystemExit("wfwatch: --agent only means something with --print; "
                         "in the full-screen view, pick the agent from the list")

    start = resolve_workflow_dir(Path(args.dir).expanduser().resolve()) if args.dir else None

    if args.list:
        wfs = scan_workflows(projects, args.all)
        if args.json:
            json.dump([w.as_dict() for w in wfs], sys.stdout, indent=2)
            sys.stdout.write("\n")
            return 0
        if not wfs:
            print(no_workflows_message(projects, args.all), file=sys.stderr)
            return 0
        for wf in wfs:
            print(f"{(wf.wf_name or wf.name):<26} {wf.name:<18} {wf.agents:>2} agents  "
                  f"{wf.state:<11} {ago(wf.mtime):<9} {wf.project}")
        return 0

    if args.plain:
        if start is None:
            start = newest_workflow(projects, args.all)
            print(f"# watching {start}", file=sys.stderr)
        print_mode(start, want_color(args.color, sys.stdout), args.follow, args.agent, args.tail)
        return 0

    if curses is None:
        print("wfwatch: this Python has no curses module, so the full-screen view is "
              "unavailable.\n         --list and --print work everywhere; on Windows, "
              "`pip install windows-curses` adds the TUI.", file=sys.stderr)
        return 1
    if not is_tty(sys.__stdout__):
        # curses would paint its escape sequences into the redirect target, and the
        # error it raises on the way out says nothing useful about why.
        print("wfwatch: the full-screen view needs a terminal on stdout\n"
              "         use --print to stream it, or --list, when redirecting or piping",
              file=sys.stderr)
        return 1
    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(tui, projects, start, args.all, args.tail, args.max_events)
    except curses.error as e:
        # No terminal, or one curses cannot drive: a cron job, a pipe, TERM unset.
        term = os.environ.get("TERM", "")
        print(f"wfwatch: the full-screen view could not start: {e}\n"
              f"         TERM is {term or 'not set'}. --list and --print need no terminal.",
              file=sys.stderr)
        return 1
    return 0


def run() -> int:
    """main(), with the exit behaviour a command-line tool is expected to have."""
    try:
        return main()
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:  # pragma: no cover - `wfwatch --print | head`
        # Stop Python from reporting the broken pipe again while flushing at exit.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(run())
