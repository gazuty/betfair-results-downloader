"""requirements.lock.txt records what the scheduled job runs with.

It is only useful while it is exact and complete: a range would let the
installed set drift unrecorded, and a declared dependency missing from the
lock would be absent after ``pip install -e . --no-deps``.
"""

import re
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

# tomllib is standard library from Python 3.11. The package still supports
# 3.10, where this one test is skipped; the lock is the same file on every
# version, so the other versions in the CI matrix cover it.
tomllib = pytest.importorskip("tomllib")

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK = REPO_ROOT / "requirements.lock.txt"


def _lock_lines() -> list[str]:
    return [
        line.strip()
        for line in LOCK.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]


def _locked() -> dict[str, str]:
    return {
        canonicalize_name(name): version
        for name, version in (line.split("==", 1) for line in _lock_lines())
    }


def test_every_line_is_an_exact_pin():
    for line in _lock_lines():
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9._!+-]+", line), line


def test_no_package_is_locked_twice():
    names = [canonicalize_name(line.split("==")[0]) for line in _lock_lines()]
    assert len(names) == len(set(names))


def test_every_runtime_dependency_is_locked_within_its_range():
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]
    locked = _locked()
    for spec in project["dependencies"]:
        requirement = Requirement(spec)
        name = canonicalize_name(requirement.name)
        assert name in locked, f"{spec} is in pyproject.toml but not in the lock"
        assert requirement.specifier.contains(locked[name], prereleases=True), (
            f"lock pins {name}=={locked[name]}, outside {spec}"
        )


def test_the_project_itself_is_not_in_the_lock():
    assert "betfair-results-downloader" not in _locked()
