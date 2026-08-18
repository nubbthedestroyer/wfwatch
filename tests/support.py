"""Synthetic Claude Code project trees for the tests.

The real layout wfwatch reads looks like this:

    <projects>/<project-slug>/<session-uuid>/subagents/workflows/<wf-id>/agent-<hex>.jsonl
    <projects>/<project-slug>/<session-uuid>/workflows/<wf-id>.json

`FakeProjects` builds that in a temp directory so no test ever touches the real
~/.claude, and so a test can produce shapes that are awkward to produce for real
(a half-written line, a log with no run state, an id collision).
"""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from pathlib import Path
from types import TracebackType
from typing import Any

EPOCH_MS = 1_786_728_948_000  # a fixed instant, so nothing in the tests depends on "now"


def iso(offset_s: float = 0.0) -> str:
    """UTC ISO-8601 timestamp with a Z suffix, offset seconds from the fixed epoch."""
    import datetime as _dt

    t = _dt.datetime.fromtimestamp(EPOCH_MS / 1000 + offset_s, tz=_dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


# ── event block builders ────────────────────────────────────────────────────
def thinking(text: str) -> dict[str, Any]:
    return {"type": "thinking", "thinking": text, "signature": "c2ln" * 20}


def says(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def tool_use(name: str, **inp: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:12], "name": name, "input": inp}


def tool_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"type": "tool_result", "content": text, "is_error": is_error}


def tool_result_blocks(text: str) -> dict[str, Any]:
    """A tool_result whose content is a list of blocks rather than a string."""
    return {"type": "tool_result", "content": [{"type": "text", "text": text}]}


class FakeAgent:
    """One agent-<hex>.jsonl log."""

    def __init__(self, wf: FakeWorkflow, agent_id: str, label: str, path: Path):
        self.wf = wf
        self.agent_id = agent_id
        self.label = label
        self.path = path
        self.clock = 0.0

    def _write(self, obj: dict[str, Any]) -> FakeAgent:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj) + "\n")
        return self

    def event(
        self,
        *blocks: dict[str, Any],
        at: float | None = None,
        typ: str = "assistant",
        **extra: Any,
    ) -> FakeAgent:
        """Append one JSONL event carrying the given content blocks."""
        if at is None:
            self.clock += 1
            at = self.clock
        obj: dict[str, Any] = {
            "type": typ,
            "agentId": self.agent_id,
            "timestamp": iso(at),
            "cwd": self.wf.projects.cwd_for(self.wf.project_slug),
            "message": {"role": "assistant", "content": list(blocks)},
        }
        obj.update(extra)
        return self._write(obj)

    def prompt(self, text: str, at: float | None = None) -> FakeAgent:
        """A user event whose content is a bare string rather than a block list."""
        if at is None:
            self.clock += 1
            at = self.clock
        return self._write(
            {
                "type": "user",
                "agentId": self.agent_id,
                "timestamp": iso(at),
                "cwd": self.wf.projects.cwd_for(self.wf.project_slug),
                "message": {"role": "user", "content": text},
            }
        )

    def api_error(self, text: str, at: float | None = None) -> FakeAgent:
        if at is None:
            self.clock += 1
            at = self.clock
        return self._write(
            {
                "type": "assistant",
                "agentId": self.agent_id,
                "timestamp": iso(at),
                "isApiErrorMessage": True,
                "message": {"content": text},
            }
        )

    def raw(self, line: str) -> FakeAgent:
        """Append a raw line — for malformed JSON and half-written-line tests."""
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)
        return self


class FakeWorkflow:
    def __init__(self, projects: FakeProjects, name: str, project: str, session: str):
        self.projects = projects
        self.name = name
        self.project = project
        self.project_slug = projects.slug(project)
        self.session = session
        self.session_dir = projects.root / self.project_slug / session
        self.wf_id = "wf_" + uuid.uuid4().hex[:11]
        self.dir = self.session_dir / "subagents" / "workflows" / self.wf_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.status = "completed"
        self.phases: list[str] = []
        self.entries: list[dict[str, Any]] = []
        self.agents: list[FakeAgent] = []

    # ── building ────────────────────────────────────────────────────────
    def phase(self, title: str) -> FakeWorkflow:
        self.phases.append(title)
        self.entries.append({"type": "workflow_phase", "index": len(self.phases), "title": title})
        return self

    def agent(
        self,
        label: str = "",
        *,
        agent_id: str | None = None,
        state: str = "done",
        model: str = "claude-opus-5",
        tokens: int = 12_345,
        duration_ms: int | None = 61_000,
        result_preview: str = "",
        last_tool: tuple[str, str] | None = None,
        in_run_state: bool = True,
    ) -> FakeAgent:
        agent_id = agent_id or uuid.uuid4().hex[:17]
        path = self.dir / f"agent-{agent_id}.jsonl"
        path.touch()
        # Claude Code drops a sidecar next to each log; wfwatch must ignore it.
        (self.dir / f"agent-{agent_id}.meta.json").write_text(
            json.dumps({"agentId": agent_id}), encoding="utf-8"
        )
        a = FakeAgent(self, agent_id, label, path)
        self.agents.append(a)
        if in_run_state:
            entry: dict[str, Any] = {
                "type": "workflow_agent",
                "index": len(self.agents),
                "label": label,
                "agentId": agent_id,
                "model": model,
                "state": state,
                "startedAt": EPOCH_MS,
                "tokens": tokens,
            }
            if self.phases:
                entry["phaseIndex"] = len(self.phases)
                entry["phaseTitle"] = self.phases[-1]
            if duration_ms is not None:
                entry["durationMs"] = duration_ms
            if result_preview:
                entry["resultPreview"] = result_preview
            if last_tool:
                entry["lastToolName"], entry["lastToolSummary"] = last_tool
            self.entries.append(entry)
        return a

    def write_state(self, **overrides: Any) -> Path:
        """Write the run-state JSON. Call after adding phases and agents."""
        state_dir = self.session_dir / "workflows"
        state_dir.mkdir(parents=True, exist_ok=True)
        f = state_dir / f"{self.wf_id}.json"
        doc: dict[str, Any] = {
            "runId": self.wf_id,
            "timestamp": iso(),
            "workflowName": self.name,
            "status": self.status,
            "startTime": EPOCH_MS,
            "agentCount": len(self.agents),
            "phases": [{"title": t} for t in self.phases],
            "workflowProgress": self.entries,
            "totalTokens": sum(
                e.get("tokens", 0) for e in self.entries if e["type"] == "workflow_agent"
            ),
        }
        doc.update(overrides)
        f.write_text(json.dumps(doc), encoding="utf-8")
        return f

    def state_file(self) -> Path:
        return self.session_dir / "workflows" / f"{self.wf_id}.json"


class FakeProjects:
    """A temp directory shaped like ~/.claude/projects."""

    def __init__(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="wfwatch-test-"))
        # Laid out as a real home would be, so a test can drive wfwatch through
        # HOME, through CLAUDE_CONFIG_DIR, or through --projects-dir.
        self.home = self._tmp
        self.config_dir = self._tmp / ".claude"
        self.root = self.config_dir / "projects"
        self.root.mkdir(parents=True)
        self._cwds: dict[str, str] = {}

    # ── lifecycle ───────────────────────────────────────────────────────
    def __enter__(self) -> FakeProjects:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)

    # ── helpers ─────────────────────────────────────────────────────────
    def slug(self, project_path: str) -> str:
        slug = "".join(c if c.isalnum() else "-" for c in project_path)
        self._cwds[slug] = project_path
        return slug

    def cwd_for(self, slug: str) -> str:
        return self._cwds.get(slug, "/tmp/project")

    def workflow(
        self, name: str, project: str = "/home/me/app", session: str | None = None
    ) -> FakeWorkflow:
        return FakeWorkflow(self, name, project, session or str(uuid.uuid4()))
