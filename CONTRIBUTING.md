# Contributing

## Development Setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

The `dev` extra installs the test, lint and type-check tools. ruff and mypy
are pinned to exact versions there, so everyone (and CI) gets the same verdict.

## Quality Checks

Run all of them before pushing. CI enforces each one:

```bash
make check              # the four commands below, in order (`make audit` checks the lock)
ruff check .
ruff format --check .   # `make format` applies the fixes
mypy
pytest -q
```

- **Lint.** The rule families are named in `pyproject.toml`
  (`[tool.ruff.lint] select`). Every exception has its reason beside it,
  there or on the `# noqa` line. Add a
  family deliberately, never by upgrading ruff.
- **Types.** `mypy` checks `src/`. New functions carry type hints.
- **Tests.** Warnings are errors (`filterwarnings = ["error"]`), so a
  deprecation in pandas or the standard library fails the suite on the day
  it appears. Run the suite from a separate checkout or worktree if you also
  run the scheduled job from this one.
- **Coverage.** `pytest --cov=betfair_results_downloader` reports it; CI
  prints the table on every run.

CI runs lint, format and types once (Python 3.14), the tests on Python 3.10
to 3.14 on Linux and on 3.14 on macOS, and a `lock` job that installs from
`requirements.lock.txt`, runs the lock tests and audits every pin against
the vulnerability advisories (`make audit` does the same locally).

Optional: `pip install pre-commit && pre-commit install` runs the lint and
format checks on each commit.

## Pull Request Workflow

Every change, however small, goes through the same loop:

1. **Branch** off `main` (`feat/...`, `fix/...`, `docs/...`). One PR per change.
2. **Plan before code** for anything non-trivial: read the affected modules and
   their tests, decide the design, and settle questions that change it up front.
3. **Tests at every layer** — pure logic, pipeline wiring and failure isolation,
   and the CLI surface. A test must be able to fail for the reason it exists.
   Tests whose expectations change by design are updated, not deleted.
4. **Local gates** before every push: `make check`.
5. **Open the PR** with an imperative title and a body that says why, what, and
   how it was verified (include any live-data check that was run).
6. **CI green** on every matrix job.
7. **Codex review.** Codex reviews on PR open; after each fix push, comment
   `@codex review` to re-run it. Treat every P1/P2 as real until disproved,
   fix it with a test, reply on the thread with what changed, and resolve the
   thread. Repeat until Codex reports no major issues on the final commit.
8. **Merge** with a merge commit once CI and Codex are both clean on the same
   commit, delete the branch, and add a `CHANGELOG.md` entry under
   `[Unreleased]` if the PR did not already.

## Running the App

```bash
python -m betfair_results_downloader run
python -m betfair_results_downloader audit
python -m betfair_results_downloader dm-report
```

## Line Endings

This repo enforces LF line endings via `.gitattributes`. Avoid manually converting
line endings or altering git autocrlf settings for this project.

## Notebook Lock (OneDrive/Windows)

Notebooks can be locked by OneDrive, VS Code, or Jupyter. If the notebook is
constantly showing as modified, you can temporarily mark it as unchanged:

```powershell
git update-index --skip-worktree notebooks/betfair_results_downloader.ipynb
```

To restore tracking after closing VS Code/Jupyter and pausing OneDrive:

```powershell
git update-index --no-skip-worktree notebooks/betfair_results_downloader.ipynb
```

## Release Process (Lightweight)

- Bump version in `pyproject.toml`
- Rename the `[Unreleased]` section in `CHANGELOG.md` to the version (add a fresh empty `[Unreleased]`)
- Run `make check`
- `git tag -a vX.Y.Z -m "..."` and `git push --follow-tags`
