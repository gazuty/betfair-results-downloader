"""The command-line package: one handler per command, and where it lives."""

from __future__ import annotations

import pytest

from betfair_results_downloader import __main__ as entry
from betfair_results_downloader import cli
from betfair_results_downloader.cli import context
from betfair_results_downloader.cli.parser import build_parser


def _commands_the_parser_accepts() -> set[str]:
    parser = build_parser()
    (subparsers,) = (
        action
        for action in parser._actions
        if hasattr(action, "choices") and action.choices
    )
    return set(subparsers.choices)


def test_every_command_the_parser_accepts_has_a_handler() -> None:
    """A command added to the parser and not to the table would crash on use."""
    assert set(cli.COMMANDS) == _commands_the_parser_accepts()


def test_python_dash_m_and_the_console_script_share_one_main() -> None:
    assert entry.main is cli.main


def test_an_unknown_command_is_refused_by_the_parser() -> None:
    with pytest.raises(SystemExit) as refused:
        cli.main(["no-such-command"])
    assert refused.value.code == 2


def test_the_repo_root_is_the_folder_that_holds_the_project_file() -> None:
    """
    The scheduled jobs are installed to run from this folder, so counting
    the wrong number of parents would point launchd at the wrong place.
    """
    root = context.repo_root()
    assert (root / "pyproject.toml").is_file()
    assert (root / "src" / "betfair_results_downloader" / "cli").is_dir()
