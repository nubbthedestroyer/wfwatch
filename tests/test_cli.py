"""The command-line surface: what each mode prints, and what it exits with."""

from __future__ import annotations

import contextlib
import io
import json
import os
import pathlib
import unittest

import wfwatch as w

from .support import FakeProjects, says, thinking, tool_use


class CliCase(unittest.TestCase):
    def setUp(self):
        self.fp = FakeProjects()
        self.addCleanup(self.fp.cleanup)
        w._state_cache.clear()
        w._project_name_cache.clear()
        w._summary_cache.clear()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = w.main(["--projects-dir", str(self.fp.root), *argv])
        return code, out.getvalue(), err.getvalue()

    def a_workflow(self, name="nightly", project="/home/me/app"):
        wf = self.fp.workflow(name, project=project)
        wf.phase("Build")
        a = wf.agent("build:api", tokens=200_800, duration_ms=61_000, result_preview="Done.")
        a.event(thinking("weighing it up"))
        a.event(tool_use("Bash", command="cargo test", description="run tests"))
        a.event(says("all green"))
        wf.write_state()
        return wf


class TestVersionAndHelp(CliCase):
    def test_version(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            w.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"wfwatch {w.__version__}")

    def test_version_matches_the_packaging_metadata(self):
        import re
        text = (pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
        found = re.search(r'^version = "([^"]+)"', text, re.M)
        assert found is not None
        self.assertEqual(found.group(1), w.__version__)

    def test_help_mentions_the_promise(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            w.main(["--help"])
        self.assertIn("Nothing is ever written", out.getvalue())


class TestList(CliCase):
    def test_one_line_per_workflow(self):
        self.a_workflow()
        code, out, _ = self.run_cli("--list", "--all")
        self.assertEqual(code, 0)
        self.assertIn("nightly", out)
        self.assertIn("1 agents", out)
        self.assertIn("app", out)

    def test_empty_is_success_with_an_explanation(self):
        code, out, err = self.run_cli("--list", "--all")
        self.assertEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("no workflow logs found", err)

    def test_json_is_parseable_and_empty_when_there_is_nothing(self):
        code, out, _ = self.run_cli("--list", "--json", "--all")
        self.assertEqual((code, json.loads(out)), (0, []))

    def test_json_carries_the_fields_a_script_needs(self):
        wf = self.a_workflow()
        _, out, _ = self.run_cli("--list", "--json", "--all")
        [row] = json.loads(out)
        self.assertEqual(row["id"], wf.wf_id)
        self.assertEqual(row["name"], "nightly")
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["path"], str(wf.dir))

    def test_missing_projects_directory_explains_itself(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = w.main(["--projects-dir", str(self.fp.home / "nowhere"), "--list"])
        self.assertEqual(code, 0)
        self.assertIn("no Claude Code projects directory", err.getvalue())
        self.assertIn("CLAUDE_CONFIG_DIR", err.getvalue())


class TestPrint(CliCase):
    def test_formats_the_stream_and_stops_with_no_follow(self):
        wf = self.a_workflow()
        code, out, _ = self.run_cli("--print", "--no-follow", str(wf.dir))
        self.assertEqual(code, 0)
        self.assertIn("build:api", out)          # the workflow's label, not a hex id
        self.assertIn("~ thinking", out)
        self.assertIn("> Bash — run tests", out)
        self.assertIn("● says", out)
        self.assertIn("all green", out)

    def test_no_escape_sequences_when_colour_is_off(self):
        wf = self.a_workflow()
        _, out, _ = self.run_cli("--print", "--no-follow", "--color", "never", str(wf.dir))
        self.assertNotIn("\033", out)

    def test_colour_when_asked_for(self):
        wf = self.a_workflow()
        _, out, _ = self.run_cli("--print", "--no-follow", "--color", "always", str(wf.dir))
        self.assertIn("\033[", out)

    def test_restricted_to_one_agent_by_label(self):
        wf = self.fp.workflow("f")
        wf.agent("build:api").event(says("from api"))
        wf.agent("build:ui").event(says("from ui"))
        wf.write_state()
        _, out, _ = self.run_cli("--print", "--no-follow", "--agent", "build:ui", str(wf.dir))
        self.assertIn("from ui", out)
        self.assertNotIn("from api", out)

    def test_restricted_to_one_agent_by_id_prefix(self):
        wf = self.fp.workflow("f")
        a = wf.agent("build:api")
        a.event(says("from api"))
        wf.agent("build:ui").event(says("from ui"))
        wf.write_state()
        _, out, _ = self.run_cli("--print", "--no-follow", "--agent", a.agent_id[:8], str(wf.dir))
        self.assertIn("from api", out)
        self.assertNotIn("from ui", out)

    def test_an_agent_that_does_not_exist_says_so(self):
        wf = self.fp.workflow("f")
        wf.agent("build:api").event(says("x"))
        wf.write_state()
        with self.assertRaises(SystemExit) as cm:
            self.run_cli("--print", "--no-follow", "--agent", "typo", str(wf.dir))
        self.assertIn("no agent matching", str(cm.exception))
        self.assertIn("build:api", str(cm.exception))    # …and what it could have been

    def test_tail_limits_the_replay(self):
        wf = self.fp.workflow("f")
        a = wf.agent("one")
        for i in range(10):
            a.event(says(f"line {i}"), at=i)
        _, out, _ = self.run_cli("--print", "--no-follow", "--tail", "2", str(wf.dir))
        self.assertNotIn("line 7", out)
        self.assertIn("line 9", out)

    def test_a_legacy_locale_mangles_rather_than_crashes(self):
        # The tool's own glyphs (● ~ … —) are not encodable in latin-1, and someone
        # somewhere still runs with LC_ALL=en_US.ISO8859-1.
        wf = self.a_workflow()
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="latin-1", newline="")
        w.print_mode(wf.dir, color=False, follow=False, out=stream)
        stream.flush()
        self.assertIn(b"all green", raw.getvalue())

    def test_an_over_long_label_is_cut_to_the_name_column(self):
        wf = self.fp.workflow("f")
        wf.agent("build:an-exceedingly-long-agent-label").event(says("hello"))
        wf.write_state()
        _, out, _ = self.run_cli("--print", "--no-follow", str(wf.dir))
        heads = [line for line in out.splitlines() if "says" in line]
        self.assertTrue(heads)
        self.assertEqual(heads[0].index("●"), 9 + 24 + 1)

    def test_a_directory_above_the_workflow_resolves(self):
        wf = self.a_workflow()
        code, out, _ = self.run_cli("--print", "--no-follow", str(wf.session_dir))
        self.assertEqual(code, 0)
        self.assertIn("all green", out)


class TestArgumentErrors(CliCase):
    def assert_exits(self, *argv: str, contains: str = ""):
        with self.assertRaises(SystemExit) as cm:
            self.run_cli(*argv)
        self.assertIn(contains, str(cm.exception))

    def test_json_without_list(self):
        self.assert_exits("--json", contains="--list")

    def test_agent_without_print(self):
        self.assert_exits("--agent", "x", contains="--print")

    def test_negative_tail(self):
        self.assert_exits("--tail", "-1", contains="--tail")

    def test_absurd_max_events(self):
        self.assert_exits("--max-events", "5", contains="--max-events")

    def test_list_and_print_are_mutually_exclusive(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            w.main(["--list", "--print"])
        self.assertEqual(cm.exception.code, 2)

    def test_a_directory_that_is_not_there(self):
        self.assert_exits(str(self.fp.home / "nope"), contains="not a directory")


class TestProjectsLocation(CliCase):
    def test_default_is_under_the_home_directory(self):
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self.assertEqual(w.default_projects_dir().parts[-2:], (".claude", "projects"))

    def test_claude_config_dir_wins(self):
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.fp.config_dir)
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)
        self.assertEqual(w.default_projects_dir(), self.fp.root)

    def test_a_list_of_config_dirs_takes_the_first(self):
        os.environ["CLAUDE_CONFIG_DIR"] = f"{self.fp.config_dir},/somewhere/else"
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)
        self.assertEqual(w.default_projects_dir(), self.fp.root)

    def test_an_empty_setting_is_ignored(self):
        os.environ["CLAUDE_CONFIG_DIR"] = "   "
        self.addCleanup(os.environ.pop, "CLAUDE_CONFIG_DIR", None)
        self.assertEqual(w.default_projects_dir().parts[-2:], (".claude", "projects"))


class TestColourChoice(CliCase):
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    def setUp(self):
        super().setUp()
        for var in ("NO_COLOR", "TERM"):
            self.addCleanup(os.environ.pop, var, None)
            os.environ.pop(var, None)

    def test_auto_follows_the_stream(self):
        self.assertTrue(w.want_color("auto", self.Tty()))
        self.assertFalse(w.want_color("auto", io.StringIO()))

    def test_no_color_is_obeyed(self):
        os.environ["NO_COLOR"] = "1"
        self.assertFalse(w.want_color("auto", self.Tty()))
        self.assertTrue(w.want_color("always", self.Tty()))   # an explicit flag still wins

    def test_dumb_terminal(self):
        os.environ["TERM"] = "dumb"
        self.assertFalse(w.want_color("auto", self.Tty()))

    def test_never_and_always(self):
        self.assertFalse(w.want_color("never", self.Tty()))
        self.assertTrue(w.want_color("always", io.StringIO()))

    def test_a_stream_that_cannot_answer(self):
        class Odd:
            pass
        self.assertFalse(w.want_color("auto", Odd()))


class TestWithoutCurses(CliCase):
    """Windows has no curses in the stdlib. The two non-TUI modes must still work,
    and the TUI must explain itself rather than failing to import."""

    def without_curses(self, *argv: str) -> tuple[int, str, str]:
        import subprocess
        import sys
        code = ("import sys; sys.modules['curses'] = None; import wfwatch;"
                "sys.exit(wfwatch.main(sys.argv[1:]))")
        proc = subprocess.run(
            [sys.executable, "-c", code, "--projects-dir", str(self.fp.root), *argv],
            capture_output=True, text=True,
            cwd=str(pathlib.Path(__file__).resolve().parents[1]),
        )
        return proc.returncode, proc.stdout, proc.stderr

    def test_list_still_works(self):
        self.a_workflow()
        code, out, _ = self.without_curses("--list", "--all")
        self.assertEqual(code, 0)
        self.assertIn("nightly", out)

    def test_print_still_works(self):
        wf = self.a_workflow()
        code, out, _ = self.without_curses("--print", "--no-follow", str(wf.dir))
        self.assertEqual(code, 0)
        self.assertIn("all green", out)

    def test_the_tui_says_what_to_do_instead(self):
        code, _, err = self.without_curses("--all")
        self.assertEqual(code, 1)
        self.assertIn("no curses module", err)
        self.assertIn("windows-curses", err)


class TestNoTerminal(CliCase):
    def test_it_refuses_to_paint_a_full_screen_into_a_pipe(self):
        # `wfwatch > out.txt` is a natural mistake. Without this guard curses paints
        # its escape sequences into the file and then fails with something unrelated.
        import subprocess
        import sys
        env = {k: v for k, v in os.environ.items() if k != "TERM"}
        proc = subprocess.run(
            [sys.executable, "wfwatch.py", "--projects-dir", str(self.fp.root)],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
            cwd=str(pathlib.Path(__file__).resolve().parents[1]),
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("needs a terminal on stdout", proc.stderr)
        self.assertIn("--print", proc.stderr)          # …and what to use instead
        self.assertNotIn("Traceback", proc.stderr)
        self.assertNotIn("\033", proc.stdout)         # nothing was painted into the pipe


class TestExitBehaviour(CliCase):
    def test_interrupt_exits_with_130(self):
        original = w.main
        w.main = lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())  # type: ignore[assignment]
        self.addCleanup(setattr, w, "main", original)
        self.assertEqual(w.run(), 130)

    def test_the_console_script_entry_point_exists(self):
        self.assertTrue(callable(w.run))


if __name__ == "__main__":
    unittest.main()
