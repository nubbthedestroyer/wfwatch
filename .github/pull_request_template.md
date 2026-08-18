## What this changes

<!-- One concern per PR. -->

## How you verified it

<!-- Which workflow you watched, what you saw before and after. -->

## Checklist

- [ ] `python3 -m unittest discover -s tests -t .` passes
- [ ] `uvx ruff check . && uvx mypy --strict wfwatch.py` is clean
- [ ] Still one file, standard library only, Python 3.10 floor
- [ ] Still never writes to `~/.claude`
- [ ] `CHANGELOG.md` updated under `## Unreleased`
