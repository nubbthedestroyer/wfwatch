"""Parsing and formatting: the half of wfwatch that turns log JSON into display lines."""

from __future__ import annotations

import json
import os
import time
import unittest

import wfwatch as w

from .support import says, thinking, tool_result, tool_result_blocks, tool_use


class TestSmallFormatters(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(w.fmt_tokens(None), "")
        self.assertEqual(w.fmt_tokens(0), "")
        self.assertEqual(w.fmt_tokens(1500), "1.5k")
        self.assertEqual(w.fmt_tokens(200_800), "200.8k")
        self.assertEqual(w.fmt_tokens(2_500_000), "2.50M")

    def test_duration(self):
        self.assertEqual(w.fmt_dur(None), "")
        self.assertEqual(w.fmt_dur(0), "")
        self.assertEqual(w.fmt_dur(-5), "")  # a clock skew must not print "-1m 00s"
        self.assertEqual(w.fmt_dur(5_000), "5s")
        self.assertEqual(w.fmt_dur(61_000), "1m 01s")
        self.assertEqual(w.fmt_dur(1_509_000), "25m 09s")

    def test_ago(self):
        now = 1_000_000.0
        self.assertEqual(w.ago(now, now), "0s ago")
        self.assertEqual(w.ago(now - 90, now), "1m ago")
        self.assertEqual(w.ago(now - 7200, now), "2h ago")
        self.assertEqual(w.ago(now - 200_000, now), "2d ago")
        self.assertEqual(w.ago(now + 500, now), "0s ago")  # a file dated in the future

    def test_clip(self):
        self.assertEqual(w._clip("a  b\n c", 40), "a b c")
        self.assertEqual(w._clip("abcdefghij", 5), "abcd…")


class TestDisplayWidth(unittest.TestCase):
    """A terminal column is not a character."""

    def test_ascii(self):
        self.assertEqual(w.dwidth("hello"), 5)
        self.assertEqual(w.dcut("hello", 3), "hel")
        self.assertEqual(w.dpad("hi", 5), "hi   ")

    def test_wide_characters_count_double(self):
        self.assertEqual(w.dwidth("日本語"), 6)
        self.assertEqual(w.dcut("日本語テキスト", 6), "日本語")
        self.assertEqual(w.dcut("日本語", 5), "日本")     # never splits a cell
        self.assertEqual(w.dpad("日本", 6), "日本  ")

    def test_combining_marks_count_for_nothing(self):
        self.assertEqual(w.dwidth("e\u0301"), 1)

    def test_clipping_is_measured_in_columns(self):
        # 24 characters, 48 columns: cutting at 20 characters would still overflow.
        line = "日本語のテキスト" * 3
        self.assertLessEqual(w.dwidth(w._fit(line, 20)), 20)
        self.assertLessEqual(w.dwidth(w._clip(line, 20)), 20)

    def test_a_padded_column_lines_up_whatever_is_in_it(self):
        rows = [w.dpad(name, 12) + "|" for name in ("build:api", "ビルド", "e\u0301clair")]
        self.assertEqual({w.dwidth(r) for r in rows}, {13})


class TestNumbersFromTheRunState(unittest.TestCase):
    """The run-state file is written by something else; it may hold anything."""

    def test_strings_and_nonsense_do_not_raise(self):
        for bad in ("61000", None, "", [], {}, "not a number", float("nan")):
            w.fmt_dur(bad)
            w.fmt_tokens(bad)

    def test_numeric_strings_still_format(self):
        self.assertEqual(w.fmt_dur("61000"), "1m 01s")
        self.assertEqual(w.fmt_tokens("200800"), "200.8k")


class TestTimestamps(unittest.TestCase):
    def setUp(self):
        if not hasattr(time, "tzset"):
            self.skipTest("no tzset on this platform")
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def test_parses_utc_z(self):
        epoch, shown = w.parse_ts("2026-08-14T17:38:32.705Z")
        self.assertEqual(shown, "17:38:32")
        self.assertAlmostEqual(epoch, 1786729112.705, places=3)

    def test_offsets_are_converted(self):
        a, _ = w.parse_ts("2026-08-14T17:38:32.705Z")
        b, _ = w.parse_ts("2026-08-14T19:38:32.705+02:00")
        self.assertEqual(a, b)

    def test_local_time_is_used_for_display(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        _, shown = w.parse_ts("2026-08-14T17:38:32.705Z")
        self.assertEqual(shown, "13:38:32")  # UTC-4 in August

    def test_run_state_instants_in_either_encoding(self):
        # The run state writes startedAt as epoch-ms or as ISO-8601, depending on
        # who wrote it. Both have to yield an elapsed time.
        self.assertEqual(w.epoch_ms(1786728948328), 1786728948328.0)
        self.assertEqual(w.epoch_ms("1786728948328"), 1786728948328.0)
        self.assertAlmostEqual(w.epoch_ms("2026-08-14T17:38:32.705Z"),
                               w.iso_epoch("2026-08-14T17:38:32.705Z") * 1000, places=0)

    def test_a_nonsense_instant_is_zero_not_an_exception(self):
        for bad in (None, True, "", "  ", "not a time", [], {}, float("inf")):
            self.assertEqual(w.epoch_ms(bad), 0.0, bad)

    def test_junk_never_raises(self):
        self.assertEqual(w.parse_ts(""), (0.0, "--:--:--"))
        self.assertEqual(w.parse_ts("not a timestamp at all")[0], 0.0)
        self.assertEqual(w.parse_ts("2026-13-45T99:99:99Z")[0], 0.0)


class TestSanitising(unittest.TestCase):
    def test_escape_sequences_are_stripped(self):
        # Log content is whatever a tool printed. Handing it to the terminal
        # verbatim would let it move the cursor or repaint the screen.
        dirty = "\x1b[2Jred\x07 \x00text\r"
        self.assertEqual(w.clean(dirty), "[2Jred text")

    def test_tabs_become_spaces(self):
        self.assertEqual(w.clean("a\tb"), "a   b")

    def test_body_clips_a_huge_single_line(self):
        [line] = w._body(["x" * 50_000])
        self.assertLess(len(line), w.MAX_BODY_CHARS + 40)
        self.assertIn("chars", line)

    def test_body_caps_line_count(self):
        body = w._body([f"line {i}" for i in range(w.MAX_BODY_LINES + 25)])
        self.assertEqual(len(body), w.MAX_BODY_LINES + 1)
        self.assertEqual(body[-1], "… +25 more lines")


class TestToolSummary(unittest.TestCase):
    def test_bash_shows_its_description_and_command(self):
        head, body = w.tool_summary("Bash", {"description": "list", "command": "ls -la"})
        self.assertEqual(head, "Bash — list")
        self.assertEqual(body, ["ls -la"])

    def test_bash_without_description(self):
        head, _ = w.tool_summary("Bash", {"command": "ls"})
        self.assertEqual(head, "Bash")

    def test_long_command_is_cut(self):
        _, body = w.tool_summary("Bash", {"command": "\n".join(str(i) for i in range(20))})
        self.assertEqual(body[-1], "…")
        self.assertEqual(len(body), 7)

    def test_read_write_edit(self):
        self.assertEqual(w.tool_summary("Read", {"file_path": "a.py"})[0], "Read a.py")
        self.assertEqual(w.tool_summary("Read", {"file_path": "a.py", "offset": 10, "limit": 5})[0],
                         "Read a.py  (offset 10, limit 5)")
        self.assertEqual(w.tool_summary("Write", {"file_path": "a", "content": "x\ny"})[1],
                         ["2 lines"])
        head, body = w.tool_summary("Edit", {"file_path": "a", "old_string": "one",
                                             "new_string": "two"})
        self.assertEqual((head, body), ("Edit a", ["- one", "+ two"]))

    def test_grep_and_web(self):
        self.assertEqual(w.tool_summary("Grep", {"pattern": "def", "path": "src"})[0],
                         "Grep def  src")
        self.assertEqual(w.tool_summary("WebFetch", {"url": "https://x.test"})[0],
                         "WebFetch https://x.test")

    def test_unknown_tool_falls_back_to_its_input(self):
        head, body = w.tool_summary("MysteryTool", {"a": 1})
        self.assertEqual(head, "MysteryTool")
        self.assertIn('"a": 1', body[0])

    def test_unserialisable_input_does_not_raise(self):
        head, body = w.tool_summary("MysteryTool", {"when": object()})
        self.assertEqual(head, "MysteryTool")
        self.assertTrue(body)


def line(obj) -> str:
    return json.dumps(obj)


def event(*blocks, agent="a1b2c3d4e5f60718", ts="2026-08-14T17:38:32.705Z", **extra):
    obj = {"type": "assistant", "agentId": agent, "timestamp": ts,
           "message": {"content": list(blocks)}}
    obj.update(extra)
    return line(obj)


class TestParseLine(unittest.TestCase):
    def test_thinking_is_unwrapped_from_its_signature(self):
        [ev] = w.parse_line(event(thinking("first\nsecond")))
        self.assertEqual((ev.kind, ev.head, ev.body), ("thinking", "thinking", ["first", "second"]))

    def test_text(self):
        [ev] = w.parse_line(event(says("all done")))
        self.assertEqual((ev.kind, ev.head, ev.body), ("text", "says", ["all done"]))

    def test_empty_text_is_dropped(self):
        self.assertEqual(w.parse_line(event(says("   \n  "))), [])
        self.assertEqual(w.parse_line(event(thinking(" "))), [])

    def test_tool_use_and_result(self):
        evs = w.parse_line(event(tool_use("Read", file_path="x.py"), tool_result("body")))
        self.assertEqual([e.kind for e in evs], ["tool", "result"])
        self.assertEqual(evs[0].head, "Read x.py")

    def test_result_truncates_with_a_count(self):
        [ev] = w.parse_line(event(tool_result("\n".join(str(i) for i in range(30)))))
        self.assertEqual(len(ev.body), w.RESULT_LINES + 1)
        self.assertEqual(ev.body[-1], f"… +{30 - w.RESULT_LINES} more lines")

    def test_result_content_as_blocks(self):
        [ev] = w.parse_line(event(tool_result_blocks("from a block")))
        self.assertEqual(ev.body, ["from a block"])

    def test_error_result(self):
        [ev] = w.parse_line(event(tool_result("boom", is_error=True)))
        self.assertEqual(ev.kind, "error")

    def test_api_error_message(self):
        [ev] = w.parse_line(event(says("x"), isApiErrorMessage=True))
        self.assertEqual(ev.kind, "error")

    def test_string_content_is_a_prompt(self):
        [ev] = w.parse_line(line({"type": "user", "agentId": "a1", "timestamp": "",
                                  "message": {"content": "do the thing"}}))
        self.assertEqual((ev.kind, ev.head, ev.body), ("user", "prompt", ["do the thing"]))

    def test_attachments_are_skipped(self):
        self.assertEqual(w.parse_line(line({"type": "attachment", "message": {"content": []}})), [])

    def test_malformed_input_is_survivable(self):
        for raw in ("", "   ", "{not json", "[]", "null", '"a string"',
                    line({"message": None}), line({"message": {"content": 7}}),
                    line({"message": {"content": [None, 3, {"type": "nope"}]}})):
            self.assertEqual(w.parse_line(raw), [], raw)

    def test_agent_id_is_kept_whole(self):
        # The display shortens it; conflating two agents that share a prefix would
        # merge their output, so the event itself keeps the full id.
        [ev] = w.parse_line(event(says("x"), agent="deadbeef" * 2))
        self.assertEqual(ev.agent, "deadbeef" * 2)

    def test_control_characters_never_reach_the_screen(self):
        [ev] = w.parse_line(event(says("safe\x1b[31m red")))
        self.assertNotIn("\x1b", ev.body[0])


class TestDisplayNames(unittest.TestCase):
    def test_labels_win(self):
        run = w.RunState(by_id={"aaaa1111bbbb": {"label": "build:api"}})
        self.assertEqual(w.display_names(["aaaa1111bbbb"], run), {"aaaa1111bbbb": "build:api"})

    def test_unlabelled_agents_get_a_short_hex_id(self):
        names = w.display_names(["0123456789abcdef"], w.RunState())
        self.assertEqual(names["0123456789abcdef"], "01234567")

    def test_colliding_prefixes_are_lengthened(self):
        a, b = "abcdefgh" + "1111", "abcdefgh" + "2222"
        names = w.display_names([a, b], w.RunState())
        self.assertNotEqual(names[a], names[b])
        self.assertEqual(len(names[a]), 9)

    def test_run_state_matches_a_truncated_id(self):
        run = w.RunState(by_id={"aaaabbbbccccdddd": {"label": "build:api"}})
        self.assertEqual(run.label("aaaabbbbccccdddd"), "build:api")
        self.assertEqual(run.label("aaaabbbb"), "build:api")
        self.assertEqual(run.label("ffff"), "")

    def test_ambiguous_truncation_resolves_to_nothing(self):
        run = w.RunState(by_id={"aaaa1111": {"label": "one"}, "aaaa2222": {"label": "two"}})
        self.assertEqual(run.label("aaaa"), "")


class TestRender(unittest.TestCase):
    """render() has to work in a process with no terminal, or none of this is testable."""

    def make(self, kind="text", head="says", body=None, agent="abcdef0123456789"):
        return w.Event(0.0, "10:00:00", agent, kind, head, body or [])

    def test_head_line_layout(self):
        [(text, _)] = w.render(self.make(body=[]), 80, {"abcdef0123456789": "build:api"}, 10)
        self.assertEqual(text, "10:00:00 build:api  ● says")

    def test_body_is_indented_under_the_head(self):
        lines = w.render(self.make(body=["one", "two"]), 80, {}, 8)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[1][0].startswith(" " * 20))
        self.assertEqual(lines[1][0].strip(), "one")

    def test_long_body_wraps_to_the_width(self):
        lines = w.render(self.make(body=["word " * 60]), 60, {}, 8)
        self.assertGreater(len(lines), 2)
        self.assertTrue(all(len(t) <= 60 for t, _ in lines))

    def test_narrow_width_does_not_explode(self):
        lines = w.render(self.make(body=["a b c d e"]), 5, {}, 8)
        self.assertTrue(lines)

    def test_attributes_are_plain_ints_without_curses(self):
        for _, a in w.render(self.make(kind="error", body=["x"]), 80, {}, 8):
            self.assertIsInstance(a, int)

    def test_an_over_long_label_cannot_break_the_alignment(self):
        # namew caps the column at 24; a 34-character label must be cut to fit it
        # rather than shoving the rest of the line right.
        long = "build:a-very-long-agent-label-here"
        ev = self.make(body=["under it"], agent="aaaa")
        lines = w.render(ev, 120, {"aaaa": long}, 24)
        head, body = lines[0][0], lines[1][0]
        self.assertEqual(head.index("●"), len(body) - len(body.lstrip()) - 2)

    def test_wide_text_wraps_to_the_column_budget(self):
        ev = self.make(body=["日本語のテキスト" * 20])
        for text, _ in w.render(ev, 80, {}, 8):
            self.assertLessEqual(w.dwidth(text), 80)

    def test_ascii_wrapping_still_breaks_on_words(self):
        self.assertEqual(w.wrap("alpha beta gamma", 12), ["alpha beta ", "  gamma"])

    def test_unnamed_agent_falls_back_to_its_id(self):
        [(text, _)] = w.render(self.make(body=[]), 80, {}, 8)
        self.assertIn("abcdef01", text)


if __name__ == "__main__":
    unittest.main()
