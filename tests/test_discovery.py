"""Finding workflows on disk, and reading the run state that names their agents."""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

import wfwatch as w

from .support import FakeProjects, says, tool_use


class DiscoveryCase(unittest.TestCase):
    def setUp(self):
        self.fp = FakeProjects()
        self.addCleanup(self.fp.cleanup)
        # The caches are keyed on paths, and a temp directory can be reused.
        w._state_cache.clear()
        w._project_name_cache.clear()
        w._summary_cache.clear()

    def chdir(self, path: Path):
        here = Path.cwd()
        os.chdir(path)
        self.addCleanup(os.chdir, here)


class TestSlug(DiscoveryCase):
    def test_separators_and_dots_become_dashes(self):
        self.assertEqual(w.slugify("/Users/me/repos/app"), "-Users-me-repos-app")
        # A worktree under .claude is the case that a naive "/" replacement gets wrong.
        self.assertEqual(w.slugify("/Users/me/app/.claude/worktrees/wt-1"),
                         "-Users-me-app--claude-worktrees-wt-1")

    def test_case_and_digits_survive(self):
        self.assertEqual(w.slugify("/A/b2/C_d"), "-A-b2-C-d")


class TestProjectRoots(DiscoveryCase):
    def setUp(self):
        super().setUp()
        self.project = self.fp.home / "work" / "app"
        (self.project / "src" / "deep").mkdir(parents=True)
        self.wf = self.fp.workflow("flow", project=str(self.project))
        self.wf.agent("build").event(says("hello"))
        self.wf.write_state()

    def test_matches_the_current_directory(self):
        self.chdir(self.project)
        roots = w.project_roots(self.fp.root, all_projects=False)
        self.assertEqual([r.name for r in roots], [w.slugify(self.project)])

    def test_matches_from_a_subdirectory(self):
        # Claude Code keys the project on where it was started, which is often
        # above where you happen to be standing.
        self.chdir(self.project / "src" / "deep")
        roots = w.project_roots(self.fp.root, all_projects=False)
        self.assertEqual([r.name for r in roots], [w.slugify(self.project)])

    def test_unrelated_directory_falls_back_to_everything(self):
        other = self.fp.home / "elsewhere"
        other.mkdir()
        self.chdir(other)
        self.assertEqual(len(w.project_roots(self.fp.root, all_projects=False)), 1)

    def test_missing_projects_directory_is_empty_not_an_error(self):
        self.assertEqual(w.project_roots(self.fp.root / "nope", all_projects=True), [])


class TestScan(DiscoveryCase):
    def test_finds_a_workflow_and_reads_its_run_state(self):
        wf = self.fp.workflow("nightly-audit", project="/home/me/app")
        wf.phase("Audit")
        wf.agent("audit:api").event(says("done"))
        wf.write_state()

        [found] = w.scan_workflows(self.fp.root, all_projects=True)
        self.assertEqual(found.wf_name, "nightly-audit")
        self.assertEqual(found.wf_status, "completed")
        self.assertEqual(found.agents, 1)
        self.assertEqual(found.project, "app")     # from the cwd field in the log
        self.assertEqual(found.path, wf.dir)

    def test_meta_sidecars_are_not_counted_as_agents(self):
        wf = self.fp.workflow("f")
        wf.agent("one").event(says("x"))
        wf.agent("two").event(says("y"))
        wf.write_state()
        self.assertEqual(w.scan_workflows(self.fp.root, all_projects=True)[0].agents, 2)

    def test_a_workflow_with_no_run_state_still_appears(self):
        wf = self.fp.workflow("f")
        wf.agent("one").event(says("x"))
        # deliberately no write_state(): this is what a workflow looks like while
        # it is still starting up
        [found] = w.scan_workflows(self.fp.root, all_projects=True)
        self.assertEqual(found.wf_name, "")
        self.assertEqual(found.name, wf.wf_id)
        self.assertEqual(found.state, "1 running")   # its log was touched just now

    def test_empty_workflow_directories_are_skipped(self):
        wf = self.fp.workflow("f")
        wf.dir.mkdir(parents=True, exist_ok=True)
        self.assertEqual(w.scan_workflows(self.fp.root, all_projects=True), [])

    def test_broken_symlink_does_not_stop_a_scan(self):
        wf = self.fp.workflow("f")
        wf.agent("real").event(says("x"))
        try:
            (wf.dir / "agent-dangling.jsonl").symlink_to(wf.dir / "gone.jsonl")
        except OSError:  # pragma: no cover - no symlink support
            self.skipTest("no symlinks here")
        [found] = w.scan_workflows(self.fp.root, all_projects=True)
        self.assertEqual(found.agents, 1)

    def test_newest_first(self):
        old = self.fp.workflow("old")
        old.agent("a").event(says("x"))
        new = self.fp.workflow("new")
        new.agent("b").event(says("y"))
        os.utime(next(old.dir.glob("*.jsonl")), (time.time() - 9000,) * 2)
        names = [f.path for f in w.scan_workflows(self.fp.root, all_projects=True)]
        self.assertEqual(names, [new.dir, old.dir])

    def test_running_count_uses_recent_activity(self):
        wf = self.fp.workflow("f")
        wf.agent("live").event(says("x"))
        wf.agent("stale").event(says("y"))
        os.utime(sorted(wf.dir.glob("*.jsonl"))[1], (time.time() - 10_000,) * 2)
        found = w.scan_workflows(self.fp.root, all_projects=True)[0]
        self.assertEqual((found.agents, found.running), (2, 1))

    def test_json_shape_is_stable(self):
        wf = self.fp.workflow("shipping")
        wf.agent("a").event(says("x"))
        wf.write_state()
        d = w.scan_workflows(self.fp.root, all_projects=True)[0].as_dict()
        self.assertEqual(set(d), {"id", "name", "path", "project", "agents", "running",
                                  "status", "modified"})
        self.assertEqual(d["name"], "shipping")
        self.assertTrue(d["modified"].endswith("Z"))
        json.dumps(d)   # must stay serialisable


class TestRunState(DiscoveryCase):
    def test_labels_phases_and_order(self):
        wf = self.fp.workflow("f")
        wf.phase("Build")
        a = wf.agent("build:api")
        wf.phase("Verify")
        wf.agent("verify:api")
        wf.write_state()

        st = w.load_run_state(wf.dir)
        self.assertEqual(st.name, "f")
        self.assertEqual(st.phases, ["Build", "Verify"])
        self.assertEqual([e["label"] for e in st.agents], ["build:api", "verify:api"])
        self.assertEqual(st.label(a.agent_id), "build:api")

    def test_missing_file_is_an_empty_state(self):
        wf = self.fp.workflow("f")
        wf.agent("a")
        self.assertEqual(w.load_run_state(wf.dir), w.RunState())

    def test_corrupt_file_is_an_empty_state(self):
        wf = self.fp.workflow("f")
        wf.agent("a")
        wf.write_state()
        wf.state_file().write_text("{ this is not json", encoding="utf-8")
        w._state_cache.clear()
        self.assertEqual(w.load_run_state(wf.dir), w.RunState())

    def test_unexpected_json_shapes_are_survivable(self):
        wf = self.fp.workflow("f")
        wf.agent("a")
        wf.write_state()
        for doc in ("[]", '"hello"', "null", '{"workflowProgress": "not a list"}',
                    '{"workflowProgress": [null, 3, {"type": "workflow_agent"}]}'):
            wf.state_file().write_text(doc, encoding="utf-8")
            w._state_cache.clear()
            w.load_run_state(wf.dir)   # must not raise

    def test_cached_until_the_file_changes(self):
        wf = self.fp.workflow("f")
        wf.agent("a")
        wf.write_state()
        first = w.load_run_state(wf.dir)
        self.assertIs(w.load_run_state(wf.dir), first)
        wf.name = "renamed"
        f = wf.write_state()
        os.utime(f, (time.time() + 5,) * 2)
        self.assertEqual(w.load_run_state(wf.dir).name, "renamed")

    def test_state_path_is_beside_the_session(self):
        wf = self.fp.workflow("f")
        wf.agent("a")
        self.assertEqual(w.state_path(wf.dir), wf.state_file())

    def test_a_directory_with_no_session_above_it_has_no_state(self):
        # Logs copied somewhere flat, or a workflow directory at the root.
        flat = self.fp.home / "loose"
        flat.mkdir()
        self.assertEqual(w.state_path(Path("/wf_abc")), Path("/wf_abc/workflows/wf_abc.json"))
        self.assertEqual(w.load_run_state(flat), w.RunState())


class TestResolveWorkflowDir(DiscoveryCase):
    def test_the_workflow_directory_itself(self):
        wf = self.fp.workflow("f")
        wf.agent("a").event(says("x"))
        self.assertEqual(w.resolve_workflow_dir(wf.dir), wf.dir)

    def test_a_parent_holding_exactly_one_workflow(self):
        wf = self.fp.workflow("f")
        wf.agent("a").event(says("x"))
        self.assertEqual(w.resolve_workflow_dir(wf.session_dir), wf.dir)

    def test_a_parent_holding_several_is_an_error_that_lists_them(self):
        session = "shared-session"
        one = self.fp.workflow("one", session=session)
        one.agent("a").event(says("x"))
        two = self.fp.workflow("two", session=session)
        two.agent("b").event(says("y"))
        with self.assertRaises(SystemExit) as cm:
            w.resolve_workflow_dir(one.session_dir)
        self.assertIn(one.wf_id, str(cm.exception))
        self.assertIn(two.wf_id, str(cm.exception))

    def test_a_directory_with_no_logs(self):
        with self.assertRaises(SystemExit):
            w.resolve_workflow_dir(self.fp.home)

    def test_a_path_that_is_not_a_directory(self):
        with self.assertRaises(SystemExit):
            w.resolve_workflow_dir(self.fp.home / "nope")


class TestAgentEntries(DiscoveryCase):
    def test_grouped_by_phase_in_workflow_order(self):
        wf = self.fp.workflow("f")
        wf.phase("Build")
        wf.agent("build:api")
        wf.agent("build:ui")
        wf.phase("Verify")
        wf.agent("verify:api")
        wf.write_state()

        _, entries = w.agent_entries(wf.dir)
        self.assertEqual([k for k, _ in entries],
                         ["all", "phase", "agent", "agent", "phase", "agent"])
        self.assertEqual([p for k, p in entries if k == "phase"], ["Build", "Verify"])
        self.assertEqual([p[0]["label"] for k, p in entries if k == "agent"],
                         ["build:api", "build:ui", "verify:api"])

    def test_a_log_with_no_run_state_entry_is_listed_under_other(self):
        wf = self.fp.workflow("f")
        wf.phase("Build")
        wf.agent("build:api")
        orphan = wf.agent("", in_run_state=False)
        wf.write_state()

        _, entries = w.agent_entries(wf.dir)
        self.assertEqual([p for k, p in entries if k == "phase"], ["Build", "other"])
        self.assertIn(orphan.agent_id, [p[1].agent_id for k, p in entries if k == "agent"])

    def test_run_state_entries_with_no_log_are_not_listed(self):
        wf = self.fp.workflow("f")
        wf.agent("real")
        wf.entries.append({"type": "workflow_agent", "label": "ghost",
                           "agentId": "ffffffffffffffff", "state": "queued"})
        wf.write_state()
        _, entries = w.agent_entries(wf.dir)
        self.assertNotIn("ghost", [p[0].get("label") for k, p in entries if k == "agent"])


class TestLastEventSummary(DiscoveryCase):
    def test_prefers_the_last_tool_or_spoken_line(self):
        from .support import tool_result
        wf = self.fp.workflow("f")
        a = wf.agent("a")
        a.event(says("early"))
        a.event(tool_use("Bash", command="ls", description="list"))
        a.event(tool_result("a\nb"))     # a bare result says nothing about the agent
        self.assertTrue(w.last_event_summary(a.path).startswith("> Bash"))

    def test_falls_back_to_a_result_when_there_is_nothing_better(self):
        from .support import tool_result
        wf = self.fp.workflow("f")
        a = wf.agent("a")
        a.event(tool_result("only this"))
        self.assertIn("only this", w.last_event_summary(a.path))

    def test_empty_log_is_empty(self):
        wf = self.fp.workflow("f")
        a = wf.agent("a")
        self.assertEqual(w.last_event_summary(a.path), "")

    def test_missing_log_is_empty(self):
        self.assertEqual(w.last_event_summary(self.fp.home / "nothing.jsonl"), "")


if __name__ == "__main__":
    unittest.main()
