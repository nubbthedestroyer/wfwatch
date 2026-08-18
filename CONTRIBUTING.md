# Contributing

Thanks for looking. `wfwatch` is deliberately small, and the constraints below are the
point of it — a patch that breaks one of them will not land, however good it is otherwise.

## The constraints

1. **One file.** All of the tool lives in `wfwatch.py`. No package, no `src/` tree.
2. **Standard library only.** No runtime dependencies, ever. If you need a library to do
   it, it does not belong here.
3. **Python 3.10 and up.** CI runs 3.10 through 3.13 on Linux and macOS.
4. **It never writes to your Claude Code data.** Every file under `~/.claude/projects`
   is opened read-only. There is a test that asserts this; keep it passing.
5. **It degrades, it does not crash.** The on-disk layout it reads is undocumented
   Claude Code internals. A missing file, a renamed field or a half-written JSONL line
   must produce a slightly emptier screen, never a traceback.

## Getting set up

```sh
git clone https://github.com/nubbthedestroyer/wfwatch
cd wfwatch
./wfwatch.py --list --all
```

That is the whole setup. There is nothing to install.

## Running the checks

The test suite is stdlib `unittest`, so it runs with nothing installed:

```sh
python3 -m unittest discover -s tests -t . -v
```

Lint and types need [uv](https://docs.astral.sh/uv/) (or your own ruff/mypy):

```sh
uvx ruff check . && uvx mypy --strict wfwatch.py
```

`mypy --strict` is clean today. Please keep it that way.

There is no `ruff format` step on purpose — the source is hand-aligned into columns and
the formatter flattens it. Match the surrounding style by eye.

## Tests

`tests/support.py` builds a synthetic `~/.claude/projects` tree in a temp directory —
fake projects, sessions, workflows, agent JSONL logs and run-state files. Use it rather
than pointing tests at your real Claude Code data:

```python
from tests.support import FakeProjects

with FakeProjects() as fp:
    wf = fp.workflow("my-flow", project="/home/me/app")
    wf.agent("build:api", events=[fp.text("done")])
    ...
```

Anything that touches the curses screens should go through the `Theme` indirection
rather than calling `curses.color_pair` directly, so it stays callable in a test
process with no terminal.

## Sending a change

- One concern per pull request.
- Add a test for anything that was a bug.
- Update `CHANGELOG.md` under `## Unreleased`.
- Describe what you *saw* — a workflow that rendered wrong, a crash, a machine it
  did not work on. The on-disk format is undocumented, so the reproduction matters
  more than the diagnosis.

## Releasing

Maintainers only:

1. Bump `__version__` in `wfwatch.py` and `version` in `pyproject.toml` (they must match —
   the release workflow checks).
2. Move `## Unreleased` to a dated version heading in `CHANGELOG.md`.
3. `git tag vX.Y.Z && git push --tags`. CI builds, tests and publishes the GitHub release.
