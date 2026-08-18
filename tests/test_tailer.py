"""The incremental tailer: what it returns, in what order, as logs are written."""

from __future__ import annotations

import io
import unittest

import wfwatch as w

from .support import FakeProjects, says, thinking, tool_use


class TailerCase(unittest.TestCase):
    def setUp(self):
        self.fp = FakeProjects()
        self.addCleanup(self.fp.cleanup)
        w._state_cache.clear()
        w._project_name_cache.clear()
        w._summary_cache.clear()
        self.wf = self.fp.workflow("f")


class TestIncrementalReads(TailerCase):
    def test_a_poll_returns_only_what_is_new(self):
        a = self.wf.agent("one")
        a.event(says("first"))
        t = w.Tailer(self.wf.dir)
        self.assertEqual([e.body[0] for e in t.poll()], ["first"])
        self.assertEqual(t.poll(), [])            # nothing appended, nothing returned
        a.event(says("second"))
        self.assertEqual([e.body[0] for e in t.poll()], ["second"])

    def test_an_agent_that_starts_later_is_picked_up(self):
        self.wf.agent("one").event(says("first"))
        t = w.Tailer(self.wf.dir)
        t.poll()
        self.wf.agent("two").event(says("from the new agent"))
        self.assertEqual([e.body[0] for e in t.poll()], ["from the new agent"])

    def test_a_half_written_line_is_held_until_it_is_finished(self):
        # The writer appends a line at a time, so a poll can land mid-line.
        a = self.wf.agent("one")
        a.raw('{"type":"assistant","agentId":"aa","timestamp":"2026-08-14T00:00:01Z",')
        t = w.Tailer(self.wf.dir)
        self.assertEqual(t.poll(), [])
        a.raw('"message":{"content":[{"type":"text","text":"complete now"}]}}\n')
        self.assertEqual([e.body[0] for e in t.poll()], ["complete now"])

    def test_a_malformed_line_is_skipped_not_fatal(self):
        a = self.wf.agent("one")
        a.raw("{ garbage\n")
        a.event(says("still here"))
        self.assertEqual([e.body[0] for e in w.Tailer(self.wf.dir).poll()], ["still here"])

    def test_truncation_restarts_from_the_beginning(self):
        a = self.wf.agent("one")
        a.event(says("before"))
        t = w.Tailer(self.wf.dir)
        t.poll()
        a.path.write_text("", encoding="utf-8")
        a.event(says("after"))
        self.assertEqual([e.body[0] for e in t.poll()], ["after"])

    def test_a_deleted_log_does_not_raise(self):
        a = self.wf.agent("one")
        a.event(says("x"))
        t = w.Tailer(self.wf.dir)
        t.poll()
        a.path.unlink()
        self.assertEqual(t.poll(), [])

    def test_an_endless_line_is_abandoned_rather_than_buffered_forever(self):
        a = self.wf.agent("one")
        a.raw("x" * (w.MAX_PARTIAL + 10))
        t = w.Tailer(self.wf.dir)
        t.poll()
        self.assertEqual(t.partial[a.path], "")

    def test_agents_lists_full_ids_and_ignores_sidecars(self):
        one = self.wf.agent("one")
        two = self.wf.agent("two")
        self.assertEqual(w.Tailer(self.wf.dir).agents(),
                         sorted([one.agent_id, two.agent_id]))


class TestOrdering(TailerCase):
    def test_agents_are_interleaved_by_time_not_by_file(self):
        a = self.wf.agent("aaa")
        b = self.wf.agent("bbb")
        a.event(says("a at 1"), at=1)
        a.event(says("a at 4"), at=4)
        b.event(says("b at 2"), at=2)
        b.event(says("b at 3"), at=3)
        self.assertEqual([e.body[0] for e in w.Tailer(self.wf.dir).poll()],
                         ["a at 1", "b at 2", "b at 3", "a at 4"])

    def test_ordering_survives_a_midnight_boundary(self):
        # Sorting on the HH:MM:SS slice puts 23:59 after 00:01 the next day.
        a = self.wf.agent("aaa")
        b = self.wf.agent("bbb")
        a.event(says("late last night"), typ="assistant",
                at=0).path.write_text("", encoding="utf-8")
        a.clock = 0
        a.event(says("before midnight"))
        a.path.write_text(
            a.path.read_text().replace('T17:38:49', 'T23:59:00'), encoding="utf-8")
        b.event(says("after midnight"))
        b.path.write_text(
            b.path.read_text().replace('T17:38:49', 'T00:01:00')
            .replace('2026-08-14', '2026-08-15'), encoding="utf-8")
        got = [e.body[0] for e in w.Tailer(self.wf.dir).poll()]
        self.assertEqual(got, ["before midnight", "after midnight"])

    def test_events_with_no_timestamp_sort_first_rather_than_crashing(self):
        a = self.wf.agent("aaa")
        a.raw('{"agentId":"aa","message":{"content":[{"type":"text","text":"no time"}]}}\n')
        a.event(says("timed"))
        self.assertEqual([e.body[0] for e in w.Tailer(self.wf.dir).poll()],
                         ["no time", "timed"])

    def test_an_untimed_event_stays_beside_its_neighbours(self):
        # It used to sort to 1970, i.e. to the top of the screen, far from the work
        # it actually belongs to.
        a = self.wf.agent("aaa")
        b = self.wf.agent("bbb")
        a.event(says("a at 1"), at=1)
        a.raw('{"agentId":"aa","message":{"content":[{"type":"text","text":"no time"}]}}\n')
        a.event(says("a at 5"), at=5)
        b.event(says("b at 3"), at=3)
        self.assertEqual([e.body[0] for e in w.Tailer(self.wf.dir).poll()],
                         ["a at 1", "no time", "b at 3", "a at 5"])

    def test_the_carried_time_survives_across_polls(self):
        a = self.wf.agent("aaa")
        a.event(says("first"), at=10)
        t = w.Tailer(self.wf.dir)
        t.poll()
        a.raw('{"agentId":"aa","message":{"content":[{"type":"text","text":"orphan"}]}}\n')
        [ev] = t.poll()
        self.assertGreater(ev.epoch, 0.0)

    def test_blocks_within_one_event_keep_their_order(self):
        a = self.wf.agent("aaa")
        a.event(thinking("first"), tool_use("Read", file_path="x"), says("last"))
        self.assertEqual([e.kind for e in w.Tailer(self.wf.dir).poll()],
                         ["thinking", "tool", "text"])


class TestTailWindow(TailerCase):
    def test_tail_keeps_only_the_last_n_events(self):
        a = self.wf.agent("aaa")
        for i in range(20):
            a.event(says(f"line {i}"), at=i)
        got = w.Tailer(self.wf.dir, tail=5).poll()
        self.assertEqual([e.body[0] for e in got],
                         [f"line {i}" for i in range(15, 20)])

    def test_tail_zero_shows_only_what_arrives_afterwards(self):
        a = self.wf.agent("aaa")
        a.event(says("history"), at=1)
        t = w.Tailer(self.wf.dir, tail=0)
        self.assertEqual(t.poll(), [])
        a.event(says("live"), at=2)
        self.assertEqual([e.body[0] for e in t.poll()], ["live"])

    def test_tail_on_a_short_log_loses_nothing(self):
        # The seek-back window is bigger than the file, so nothing may be dropped.
        a = self.wf.agent("aaa")
        a.event(says("only line"), at=1)
        self.assertEqual([e.body[0] for e in w.Tailer(self.wf.dir, tail=10).poll()],
                         ["only line"])

    def test_without_tail_all_history_is_replayed(self):
        a = self.wf.agent("aaa")
        for i in range(5):
            a.event(says(f"line {i}"), at=i)
        self.assertEqual(len(w.Tailer(self.wf.dir).poll()), 5)


class TestReadOnly(TailerCase):
    """The tool's central promise: it never writes to your Claude Code data."""

    def snapshot(self):
        out = {}
        for p in sorted(self.fp.root.rglob("*")):
            if p.is_file():
                st = p.stat()
                out[p] = (st.st_size, st.st_mtime_ns, p.read_bytes())
        return out

    def test_nothing_under_the_projects_tree_is_touched(self):
        wf = self.fp.workflow("f", project="/home/me/app")
        wf.phase("Build")
        a = wf.agent("build:api", result_preview="done")
        a.event(thinking("think")).event(tool_use("Bash", command="ls"))
        a.event(says("finished"))
        wf.write_state()

        before = self.snapshot()
        w.scan_workflows(self.fp.root, all_projects=True)
        w.load_run_state(wf.dir)
        w.agent_entries(wf.dir)
        w.last_event_summary(a.path)
        w.Tailer(wf.dir).poll()
        w.print_mode(wf.dir, color=False, follow=False, out=io.StringIO())
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
