"""The ``dm-report`` command."""

from __future__ import annotations

import argparse
import re

from . import notify


def cmd_dm_report(args: argparse.Namespace) -> int:
    """
    Render the daily DM report from the local results CSV.

    Prints the message body to stdout and, with ``--post-slack``, posts it.
    The sections, all in Australia/Sydney time, are Today, Yesterday and
    Week to date, with Week to date replaced on Sundays by Last week and
    followed by Month to date and Year to date; see
    ``reporting.daily_dm_report``.
    """
    from datetime import datetime

    # An explicit --csv is self-sufficient: results_dir is ignored downstream
    # when csv_path is set, so requiring credentials.json here would demand
    # configuration this run never reads. Leave creds as None in that case so
    # the notifier still resolves them itself if a post is needed.
    creds: dict | None = None
    results_dir = ""
    if not getattr(args, "csv", None):
        creds, _schedule_cfg = notify.load_creds_for_report(args)
        from ..paths import ResultsDirNotConfigured, resolve_results_dir

        try:
            # The shared resolver, so ~ expands here exactly as it does for
            # the scheduled run that wrote the CSV this report reads.
            results_dir = str(resolve_results_dir(creds))
        except (ResultsDirNotConfigured, AttributeError):
            # AttributeError: paths may be any JSON shape; a bare string must
            # fail this handler's way, not with a traceback.
            msg = "FAIL: paths.results_csv_dir is not configured in credentials.json"
            print(msg)
            if getattr(args, "post_slack", False):
                notify.post_to_slack(
                    f":warning: Betfair DM report failed\n{msg}", creds
                )
            return 2

    report_dt = None
    if getattr(args, "at", None):
        try:
            # Python 3.10's fromisoformat does not read a trailing "Z".
            report_dt = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", args.at))
        except ValueError as exc:
            msg = f"FAIL: invalid --at datetime, expected ISO-8601: {exc}"
            print(msg)
            if getattr(args, "post_slack", False):
                notify.post_to_slack(
                    f":warning: Betfair DM report failed\n{msg}", creds
                )
            return 2

    from ..reporting.breakout import parse_breakouts
    from ..reporting.daily_dm_report import build_daily_dm_report_from_results_dir

    # Breakouts live in credentials.json, so a run with --csv alone (which
    # never loads it) reports none.
    breakouts, breakout_problems = parse_breakouts(creds)

    try:
        report = build_daily_dm_report_from_results_dir(
            results_dir,
            report_dt=report_dt,
            csv_path=getattr(args, "csv", None),
            breakouts=breakouts,
            breakout_problems=breakout_problems,
        )
    except FileNotFoundError as exc:
        msg = f"FAIL: {exc}"
        print(msg)
        if getattr(args, "post_slack", False):
            notify.post_to_slack(f":warning: Betfair DM report failed\n{msg}", creds)
        return 1
    except Exception as exc:
        msg = f"FAIL: could not build DM report: {type(exc).__name__}: {exc}"
        print(msg)
        if getattr(args, "post_slack", False):
            notify.post_to_slack(f":warning: Betfair DM report failed\n{msg}", creds)
        return 1

    # The twice-daily report is the one message that is always read, which
    # makes it the right carrier for a disk warning: the 2026-08-30/31
    # incidents both began as a disk that filled with nothing reporting it.
    from pathlib import Path as _Path

    from ..scheduler.runner import check_disk_space

    _ok, disk_warning = check_disk_space(_Path(report.source_csv).parent)
    text = report.text
    if disk_warning:
        text = f"{text}\n\n{disk_warning}"

    if getattr(args, "show_source", False):
        print(f"Source CSV: {report.source_csv}")
        print()
    print(text)
    if getattr(args, "post_slack", False):
        return notify.post_to_slack(text, creds)
    return 0
