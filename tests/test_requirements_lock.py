"""requirements.lock.txt records what the scheduled job runs with.

It is only useful while it is exact and complete. A range would let the
installed set drift unrecorded. A package missing from the lock (declared
or pulled in by one that is) would either be absent after a ``--no-deps``
install or, without ``--no-deps``, be resolved silently at its newest
version, which is the drift the lock exists to prevent.

The dependency graph is read from the metadata of the installed packages
rather than from pyproject.toml, so the tests need no TOML parser (tomllib
is missing on Python 3.10, which the package still supports) and see the
dependencies of dependencies.
"""

import re
from importlib import metadata
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCK = REPO_ROOT / "requirements.lock.txt"
PROJECT = "betfair-results-downloader"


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


def _runtime_requirements(distribution: str) -> list[Requirement]:
    """What ``distribution`` needs on this interpreter with no extras selected."""
    requirements = []
    for spec in metadata.requires(distribution) or []:
        requirement = Requirement(spec)
        if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
            requirements.append(requirement)
    return requirements


def _runtime_closure() -> dict[str, set[str]]:
    """Every package the project needs at run time -> the packages that need it."""
    needed_by: dict[str, set[str]] = {}
    queue = [PROJECT]
    while queue:
        parent = queue.pop()
        for requirement in _runtime_requirements(parent):
            name = canonicalize_name(requirement.name)
            if name not in needed_by:
                queue.append(name)
            needed_by.setdefault(name, set()).add(parent)
    return needed_by


def test_every_line_is_an_exact_pin():
    for line in _lock_lines():
        assert re.fullmatch(r"[A-Za-z0-9._-]+==[A-Za-z0-9._!+-]+", line), line


def test_no_package_is_locked_twice():
    names = [canonicalize_name(line.split("==")[0]) for line in _lock_lines()]
    assert len(names) == len(set(names))


def test_every_declared_dependency_is_locked_within_its_range():
    locked = _locked()
    declared = _runtime_requirements(PROJECT)
    assert declared, "the installed project reports no dependencies"
    for requirement in declared:
        name = canonicalize_name(requirement.name)
        assert name in locked, f"{requirement} is declared but not in the lock"
        assert requirement.specifier.contains(locked[name], prereleases=True), (
            f"lock pins {name}=={locked[name]}, outside {requirement}"
        )


def _differs_from_lock() -> list[str]:
    """Locked packages whose installed version is not the pinned one."""
    differing = []
    for name, pinned in _locked().items():
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            installed = "not installed"
        if installed != pinned:
            differing.append(f"{name} {installed} (lock: {pinned})")
    return differing


def test_the_lock_covers_the_whole_runtime_dependency_closure():
    """Not only the declared five: also everything they pull in.

    What a package pulls in depends on its version and on the interpreter
    (pandas 2, all that Python 3.10 can install, needs pytz and tzdata;
    pandas 3 does not). The closure is only the lock's closure when the
    environment holds the locked versions, so the test runs where it was
    installed from the lock (the "lock" CI job, or a local pinned install)
    and is skipped, saying why, where it was not.
    """
    differing = _differs_from_lock()
    if differing:
        pytest.skip(f"environment was not installed from the lock: {differing[0]}")
    locked = _locked()
    closure = _runtime_closure()
    # The declared dependencies alone would make this test the previous one.
    assert len(closure) > len(_runtime_requirements(PROJECT))
    missing = {
        name: sorted(parents) for name, parents in closure.items() if name not in locked
    }
    assert not missing, f"needed at run time but not in the lock: {missing}"


def test_the_project_itself_is_not_in_the_lock():
    assert canonicalize_name(PROJECT) not in _locked()
