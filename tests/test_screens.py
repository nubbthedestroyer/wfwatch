"""The three screens, driven headlessly.

curses is only reached through put() and attr(), and neither needs an initialised
screen, so the whole TUI can be exercised against a stub window that records what
was drawn and replays a script of keystrokes.
"""

from __future__ import annotations

import unittest

import wfwatch as w

from .support import FakeProjects, says, thinking, tool_use

curses = w.curses


class FakeScreen:
    """Enough of a curses window to run the screen loops against."""

    def __init__(self, keys, h: int = 24, width: int = 100):
        self.keys = list(keys)
        self.h, self.w = h, width
        self.row: dict[int, str] = {}
        self.frames: list[dict[int, str]] = []

    # ── the curses window surface the screens use ───────────────────────
    def getmaxyx(self):
        return (self.h, self.w)

    def erase(self):
        self.row = {}

    def addnstr(self, y, x, text, n, a=0):
        self.row[y] = (" " * x + text)[: x + n]

    def refresh(self):
        self.frames.append(dict(self.row))

    def nodelay(self, flag):
        pass

    def getch(self):
        # Running out of keys means "quit", so a broken loop ends the test
        # instead of hanging it.
        return self.keys.pop(0) if self.keys else ord("q")

    # ── assertions ──────────────────────────────────────────────────────
    @property
    def text(self) -> str:
        return "\n".join("\n".join(f.values()) for f in self.frames)

    def frame_text(self, i: int = -1) -> str:
        return "\n".join(self.frames[i].values())

    def selected(self, i: int = -1) -> str:
        """The highlighted row is the one drawn in reverse video — which the stub
        cannot see, so the screens are asked instead by reading what they drew."""
        return self.frame_text(i)


ENTER = 10
DOWN = curses.KEY_DOWN if curses else 258
UP = curses.KEY_UP if curses else 259


@unittest.skipIf(curses is None, "no curses on this platform")
class ScreenCase(unittest.TestCase):
    def setUp(self):
        self.fp = FakeProjects()
        self.addCleanup(self.fp.cleanup)
        w._state_cache.clear()
        w._project_name_cache.clear()
        w._summary_cache.clear()

    def a_workflow(self, name="nightly", project="/home/me/app"):
        wf = self.fp.workflow(name, project=project)
        wf.phase("Build")
        a = wf.agent("build:api", tokens=200_800, result_preview="Done, 16 tests pass.")
        a.event(thinking("weighing it up"))
        a.event(tool_use("Bash", command="cargo test", description="run tests"))
        a.event(says("all green"))
        b = wf.agent("build:ui", state="progress")
        b.event(says("still going"))
        wf.write_state()
        return wf


class TestPicker(ScreenCase):
    def test_lists_workflows_and_returns_the_one_chosen(self):
        wf = self.a_workflow()
        screen = FakeScreen([ENTER])
        self.assertEqual(w.picker(screen, self.fp.root, all_projects=True), wf.dir)
        self.assertIn("nightly", screen.text)
        self.assertIn("2 agents", screen.text)

    def test_q_leaves_without_choosing(self):
        self.a_workflow()
        self.assertIsNone(w.picker(FakeScreen([ord("q")]), self.fp.root, all_projects=True))

    def test_arrow_keys_move_between_workflows(self):
        self.a_workflow("one")
        self.a_workflow("two")
        listed = [x.path for x in w.scan_workflows(self.fp.root, all_projects=True)]
        self.assertEqual(w.picker(FakeScreen([ENTER]), self.fp.root, True), listed[0])
        self.assertEqual(w.picker(FakeScreen([DOWN, ENTER]), self.fp.root, True), listed[1])
        self.assertEqual(w.picker(FakeScreen([DOWN, UP, ENTER]), self.fp.root, True), listed[0])

    def test_the_empty_state_says_where_it_looked(self):
        screen = FakeScreen([ord("q")])
        w.picker(screen, self.fp.root, all_projects=True)
        self.assertIn("no workflow logs found", screen.text)
        self.assertIn(str(self.fp.root), screen.text)

    def test_a_tiny_terminal_does_not_raise(self):
        self.a_workflow()
        w.picker(FakeScreen([ENTER], h=3, width=12), self.fp.root, all_projects=True)

    def test_more_workflows_than_rows_still_scroll_into_view(self):
        for i in range(30):
            self.a_workflow(f"flow-{i:02d}")
        screen = FakeScreen([DOWN] * 25 + [ENTER], h=10)
        picked = w.picker(screen, self.fp.root, all_projects=True)
        self.assertIsNotNone(picked)
        self.assertIn(w.load_run_state(picked).name, screen.frame_text())


class TestAgentPicker(ScreenCase):
    def test_shows_phases_labels_and_the_run_states_own_view(self):
        wf = self.a_workflow()
        screen = FakeScreen([ord("q")])
        self.assertIs(w.agent_picker(screen, wf.dir), w.BACK)
        text = screen.text
        self.assertIn("all agents", text)
        self.assertIn("Build", text)
        self.assertIn("build:api", text)
        self.assertIn("200.8k", text)
        self.assertIn("Done, 16 tests pass.", text)
        self.assertIn("opus-5", text)          # the claude- prefix is dropped

    def test_it_opens_on_all_agents(self):
        wf = self.a_workflow()
        self.assertIsNone(w.agent_picker(FakeScreen([ENTER]), wf.dir))

    def test_enter_on_an_agent_returns_its_full_id(self):
        wf = self.a_workflow()
        got = w.agent_picker(FakeScreen([DOWN, ENTER]), wf.dir)
        self.assertEqual(got, wf.agents[0].agent_id)

    def test_movement_never_lands_on_a_phase_heading(self):
        wf = self.a_workflow()
        # all agents -> build:api -> build:ui, stepping over the "Build" heading
        self.assertEqual(w.agent_picker(FakeScreen([DOWN, DOWN, ENTER]), wf.dir),
                         wf.agents[1].agent_id)
        # and back up again, without stopping on the heading
        self.assertEqual(w.agent_picker(FakeScreen([DOWN, DOWN, UP, ENTER]), wf.dir),
                         wf.agents[0].agent_id)
        self.assertIsNone(w.agent_picker(FakeScreen([DOWN, UP, ENTER]), wf.dir))

    def test_a_workflow_with_no_run_state_lists_its_logs_anyway(self):
        wf = self.fp.workflow("f")
        a = wf.agent("build:api")
        a.event(says("x"))
        screen = FakeScreen([ord("q")])
        w.agent_picker(screen, wf.dir)
        self.assertIn(a.agent_id[:8], screen.text)

    def test_a_tiny_terminal_does_not_raise(self):
        wf = self.a_workflow()
        w.agent_picker(FakeScreen([ord("q")], h=3, width=20), wf.dir)


class TestWatch(ScreenCase):
    def test_renders_the_merged_stream(self):
        wf = self.a_workflow()
        screen = FakeScreen([ord("q")])
        w.watch(screen, wf.dir)
        text = screen.text
        self.assertIn("thinking", text)
        self.assertIn("Bash — run tests", text)
        self.assertIn("all green", text)
        self.assertIn("still going", text)      # the other agent, interleaved

    def test_the_header_counts_agents_and_events(self):
        wf = self.a_workflow()
        screen = FakeScreen([ord("q")])
        w.watch(screen, wf.dir)
        self.assertIn("2 agents", screen.frame_text())
        self.assertIn("showing: all agents", screen.frame_text())

    def test_thinking_can_be_hidden(self):
        wf = self.a_workflow()
        screen = FakeScreen([ord("t"), ord("q")])
        w.watch(screen, wf.dir)
        self.assertIn("weighing it up", screen.frame_text(0))
        self.assertNotIn("weighing it up", screen.frame_text(-1))

    def test_results_can_be_hidden(self):
        wf = self.fp.workflow("f")
        from .support import tool_result
        wf.agent("one").event(tool_use("Read", file_path="x"), tool_result("the result body"))
        wf.write_state()
        screen = FakeScreen([ord("r"), ord("q")])
        w.watch(screen, wf.dir)
        self.assertIn("the result body", screen.frame_text(0))
        self.assertNotIn("the result body", screen.frame_text(-1))

    def test_filtering_to_one_agent(self):
        wf = self.a_workflow()
        screen = FakeScreen([ord("q")])
        w.watch(screen, wf.dir, agent_filter=wf.agents[1].agent_id)
        self.assertIn("still going", screen.text)
        self.assertNotIn("all green", screen.text)

    def test_search_jumps_to_a_match(self):
        wf = self.fp.workflow("f")
        a = wf.agent("one")
        for i in range(200):
            a.event(says(f"line {i}"), at=i)
        a.event(says("the needle"), at=300)
        wf.write_state()
        screen = FakeScreen([ord("/"), ord("n"), ord("e"), ord("e"), ENTER, ord("q")])
        w.watch(screen, wf.dir)
        self.assertIn("the needle", screen.frame_text())

    def test_scrolling_stops_at_the_end_of_the_buffer(self):
        wf = self.a_workflow()
        screen = FakeScreen([DOWN] * 50 + [ord("q")])
        w.watch(screen, wf.dir)
        # Scrolling past the last line would leave a blank screen with a live header.
        self.assertIn("all green", screen.frame_text())

    def test_events_arriving_while_watching_are_appended(self):
        wf = self.a_workflow()
        a = wf.agents[0]

        class Appending(FakeScreen):
            """Writes a new event into the log after the first frame is drawn."""

            def getch(self):
                if len(self.frames) == 1:
                    a.event(says("arrived later"), at=99)
                return super().getch()

        screen = Appending([ord("G"), ord("q")])
        self.addCleanup(setattr, w, "POLL", w.POLL)
        w.POLL = 0.0                              # poll on every pass, not on a timer
        w.watch(screen, wf.dir)
        self.assertIn("arrived later", screen.text)

    def test_labels_arriving_mid_session_replace_the_hex_ids(self):
        # A live workflow writes its logs before its run state, so the first frames
        # are hex ids. They must not stay hex until you leave and come back.
        wf = self.fp.workflow("late")
        a = wf.agent("build:api")
        a.event(says("working"))

        class WritesStateLater(FakeScreen):
            def getch(self):
                if len(self.frames) == 1:
                    wf.write_state()
                return super().getch()

        screen = WritesStateLater([ord("j"), ord("j"), ord("q")])
        self.addCleanup(setattr, w, "POLL", w.POLL)
        w.POLL = 0.0
        w.watch(screen, wf.dir)
        self.assertIn(a.agent_id[:8], screen.frame_text(0))
        self.assertIn("build:api", screen.frame_text(-1))
        self.assertIn("late", screen.frame_text(-1))     # the workflow name too

    def test_a_tiny_terminal_does_not_raise(self):
        wf = self.a_workflow()
        w.watch(FakeScreen([ord("q")], h=3, width=20), wf.dir)

    def test_the_event_buffer_is_bounded(self):
        wf = self.fp.workflow("f")
        a = wf.agent("one")
        for i in range(400):
            a.event(says(f"line {i}"), at=i)
        wf.write_state()
        screen = FakeScreen([ord("q")])
        w.watch(screen, wf.dir, max_events=100)
        self.assertIn("400 events", screen.frame_text())   # the count still counts them all
        self.assertIn("line 399", screen.frame_text())


if __name__ == "__main__":
    unittest.main()
