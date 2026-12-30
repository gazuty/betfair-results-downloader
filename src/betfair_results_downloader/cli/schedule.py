"""The ``schedule`` command: install, remove and inspect the launchd jobs."""

from __future__ import annotations

import argparse
from typing import Any

from . import context

_UNINSTALL_ACTIONS = ("uninstall", "uninstall-racecard", "uninstall-retry")


def _uninstall_job(installer: Any, action: str) -> int:
    """
    Remove one scheduled job and say which of the other jobs remain.

    Each job is removed by its own action, so ``schedule uninstall`` alone
    leaves the retry and racecard jobs running. Saying so here stops a user
    believing everything is off when two jobs still fire.
    """
    remove = getattr(installer, action.replace("-", "_"))
    result = remove()
    print(result["message"])
    if action == "uninstall":
        remaining = (
            ("retry", installer.retry_status(), "uninstall-retry"),
            ("racecard", installer.racecard_status(), "uninstall-racecard"),
        )
        for job, status, remedy in remaining:
            if status["installed"]:
                print(
                    f"NOTE: the {job} job is still installed; "
                    f"run 'betfair-results schedule {remedy}' to remove it."
                )
    return 0 if result["ok"] else 1


def cmd_schedule(args: argparse.Namespace) -> int:
    """
    Install, uninstall, query status, or show logs for the platform scheduler.

    Actions: install | uninstall | install-racecard | uninstall-racecard |
    install-retry | uninstall-retry | status | logs [--tail N]
    """
    context.configure_logging()

    from pathlib import Path

    action = args.action

    # Removing a job needs nothing from credentials.json, so the file is
    # not read for it: a broken or missing configuration must never be the
    # reason a scheduled job cannot be switched off. Every other action
    # reads it first, so a bad configuration is exit 2 on any platform.
    removing = action in _UNINSTALL_ACTIONS
    schedule_cfg = None if removing else context.load_creds_and_schedule()[1]

    try:
        from ..scheduler.installers import get_installer

        installer = get_installer()
    except RuntimeError as exc:
        print(f"FAIL: {exc}")
        return 1

    if removing:
        return _uninstall_job(installer, action)
    assert schedule_cfg is not None  # noqa: S101 - narrowed for the type checker

    if action in ("install", "install-retry"):
        # The times go into the launchd job, so they are checked here even
        # when schedule.enabled is false and validation only warned.
        from ..secrets import schedule_time_problems

        problems = schedule_time_problems(schedule_cfg)
        # --time and --retries were checked by the parser and replace the
        # file's values for `install`.
        if action == "install" and args.time:
            problems = [p for p in problems if "primary_time" not in p]
        if action == "install" and args.retries:
            problems = [p for p in problems if "retry_times" not in p]
        if problems:
            print("FAIL: invalid configuration:")
            for problem in problems:
                print(f"  - {problem}")
            return 2

    if action == "install":
        repo_root = context.repo_root()
        import sys

        venv_python = Path(sys.executable)

        # Apply CLI time overrides to schedule config if provided
        if getattr(args, "time", None) or getattr(args, "retries", None):
            from dataclasses import replace

            retry_list = args.retries or []
            schedule_cfg = replace(
                schedule_cfg,
                primary_time=args.time or schedule_cfg.primary_time,
                retry_times=tuple(retry_list)
                if retry_list
                else schedule_cfg.retry_times,
            )

        log_dir_raw = schedule_cfg.log_dir or str(repo_root / "outputs")
        log_dir = Path(log_dir_raw).expanduser()

        result = installer.install(
            schedule_cfg=schedule_cfg,
            repo_root=repo_root,
            venv_python_path=venv_python,
            log_dir=log_dir,
        )
        print(result["message"])
        return 0 if result["ok"] else 1

    if action == "install-racecard":
        import sys

        repo_root = context.repo_root()
        log_dir = Path(schedule_cfg.log_dir or str(repo_root / "outputs")).expanduser()
        result = installer.install_racecard(
            repo_root=repo_root,
            venv_python_path=Path(sys.executable),
            log_dir=log_dir,
        )
        print(result["message"])
        return 0 if result["ok"] else 1

    if action == "install-retry":
        import sys

        repo_root = context.repo_root()
        log_dir = Path(schedule_cfg.log_dir or str(repo_root / "outputs")).expanduser()
        result = installer.install_retry(
            schedule_cfg=schedule_cfg,
            repo_root=repo_root,
            venv_python_path=Path(sys.executable),
            log_dir=log_dir,
        )
        print(result["message"])
        return 0 if result["ok"] else 1

    if action == "status":
        info = installer.status()
        print(info["message"])
        if info.get("installed"):
            print(f"  installed     : {info['installed']}")
            print(f"  loaded        : {info['loaded']}")
            print(f"  pid           : {info.get('pid', 'N/A')}")
            print(f"  last_exit     : {info.get('last_exit', 'N/A')}")

            # Show both: `schedule install --time` overrides the plist for
            # that install only and writes nothing back, so the configured
            # and installed schedules can diverge with nothing to reveal it.
            configured = sorted({schedule_cfg.primary_time, *schedule_cfg.retry_times})
            installed_times = info.get("installed_times") or []
            print(f"  configured    : {', '.join(configured) or 'none'}")
            print(f"  installed at  : {', '.join(installed_times) or 'unknown'}")
            if installed_times and installed_times != configured:
                print(
                    "  WARNING       : the installed schedule does not match "
                    "credentials.json; re-run 'schedule install' to reconcile."
                )
        rc = installer.racecard_status()
        print(
            f"  racecard job  : installed={rc['installed']} loaded={rc['loaded']}"
            + ("" if rc["installed"] else " (run 'schedule install-racecard')")
        )
        rt = installer.retry_status()
        print(
            f"  retry job     : installed={rt['installed']} loaded={rt['loaded']}"
            + ("" if rt["installed"] else " (run 'schedule install-retry')")
        )
        # The jobs that publish to Azure depend on a setting only a
        # reinstall writes; show it so "reinstall once" can be checked.
        for line in installer.openssl_guard_status():
            print(f"  odbc openssl  : {line}")
        return 0

    if action == "logs":
        from pathlib import Path

        repo_root = context.repo_root()
        log_dir_raw = schedule_cfg.log_dir or str(repo_root / "outputs")
        log_dir = Path(log_dir_raw).expanduser()
        tail_n = args.tail
        output = installer.logs(log_dir=log_dir, tail_n=tail_n)
        print(output)
        return 0

    print(f"Unknown schedule action: {action!r}")
    return 2
