"""Commands that work on files already on disk: ``backup``, ``export-market-results``, ``audit``."""

from __future__ import annotations

import argparse

from ..config import parse_user_settings
from . import context


def cmd_backup(args: argparse.Namespace) -> int:
    """
    Back the working set up to every ``paths.backup_dir(s)`` now, or with
    ``--verify`` read each destination back and check it against its
    manifest.

    Every run backs up already; the command is for a first backup to a
    new destination and for the occasional restore check. Makes no
    Betfair calls. ``--verify`` reads every backed-up byte, which on a
    cloud folder downloads it.

    Exit codes: 0=success, 1=a destination is incomplete or failed its
    check, 2=bad configuration (including no destination configured).
    """
    creds, _schedule_cfg = context.load_creds_and_schedule(validate=False)

    from ..backup import run_backup, verify_backup
    from ..paths import (
        ResultsDirNotConfigured,
        resolve_backup_dirs,
        resolve_backup_extra_files,
        resolve_backup_retention,
        resolve_results_dir,
    )
    from ..run_lock import PipelineBusy, pipeline_lock
    from ..secrets import validate_credentials

    # Only the paths settings: a backup needs no Betfair login, but a
    # mistyped retention tier resolves to zero and would thin the copies.
    bad_paths = [e for e in validate_credentials(creds).errors if "paths" in e]
    if bad_paths:
        print("FAIL: invalid backup configuration:")
        for error in bad_paths:
            print(f"  - {error}")
        return 2
    try:
        backup_dirs = resolve_backup_dirs(creds)
        extra_files = resolve_backup_extra_files(creds)
    except RuntimeError as exc:
        # A "~user" entry for a user that does not exist.
        print(f"FAIL: invalid backup configuration: {exc}")
        return 2
    if not backup_dirs:
        print("FAIL: no backup destination; set paths.backup_dir or paths.backup_dirs")
        return 2

    if args.verify:
        failed = False
        for backup_dir in backup_dirs:
            result = verify_backup(backup_dir)
            when = result.written_utc or "never"
            if result.ok:
                print(
                    f"OK: {backup_dir}: {result.checked} file(s) read back "
                    f"(as of {when})."
                )
            else:
                failed = True
                print(
                    f"FAIL: {backup_dir}: {len(result.problems)} problem(s) in "
                    f"{result.checked} file(s) (as of {when})."
                )
                for problem in result.problems or ["nothing is backed up there"]:
                    print(f"  {problem}")
            for note in result.notes:
                print(f"  note: {note}")
        return 1 if failed else 0

    try:
        results_dir = resolve_results_dir(creds)
        tiers = resolve_backup_retention(
            creds, parse_user_settings(creds).snapshot_retention_days
        )
    except (ResultsDirNotConfigured, AttributeError, TypeError, ValueError) as exc:
        print(f"FAIL: invalid backup configuration: {exc}")
        return 2
    try:
        # Under the lock so the bundle is not built while a run is
        # rewriting the stores. (The hourly racecard job is outside this
        # lock; the bundle copies each store whole, so it does not matter.)
        with pipeline_lock(results_dir, command="backup"):
            warning = run_backup(
                results_dir,
                backup_dirs,
                tiers=tiers,
                extra_files=extra_files,
                status_cb=print,
            )
    except PipelineBusy as exc:
        print(f"FAIL: {exc}")
        return 1
    if warning:
        print(warning)
        return 1
    print(f"OK: backed up to {len(backup_dirs)} destination(s).")
    return 0


def cmd_export_market_results(_args: argparse.Namespace) -> int:
    """
    Rebuild the dashboard's results feed from the files on disk.

    Makes no Betfair calls: it reads the canonical, the status and
    commission stores and the racecard, and rewrites
    ``market_results.csv`` and its meta. Every run does this already; the
    command is for a rebuild after a manual repair or a first install.

    Exit codes: 0=success, 1=failure, 2=bad configuration.
    """
    creds, _schedule_cfg = context.load_creds_and_schedule(validate=False)

    from ..market_results import build_market_results_from_disk, write_market_results
    from ..paths import ResultsDirNotConfigured, resolve_results_dir
    from ..run_lock import PipelineBusy, pipeline_lock

    try:
        results_dir = resolve_results_dir(creds)
    except (ResultsDirNotConfigured, AttributeError):
        # AttributeError: paths may be any JSON shape.
        print("FAIL: paths.results_csv_dir is not configured in credentials.json")
        return 2
    try:
        # Under the lock so the feed is never built from a canonical or a
        # store that a run is half-way through replacing one after another.
        with pipeline_lock(results_dir, command="export-market-results"):
            result = build_market_results_from_disk(results_dir)
            path = write_market_results(results_dir, result)
    except PipelineBusy as exc:
        print(f"FAIL: {exc}")
        return 1
    except Exception as exc:
        print(f"FAIL: results feed not rebuilt ({type(exc).__name__}: {exc})")
        return 1
    print(f"OK: {result.message} Written to {path}.")
    for warning in result.warnings:
        print(warning)
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    """
    Report missing settled-date gaps in the canonical CSV.

    Scans ``cleared_orders_cleaned.csv`` in the resolved results directory
    and prints the UTC calendar days inside the audit window (``--window``
    days back from today, default 90) on which no bet settled. A day with
    no bets looks the same as a day that was never downloaded, so the list
    is where to look, not proof of a gap.

    Exit codes: 0=report produced (gaps or not), 1=nothing to audit (no
    canonical CSV, or no readable settled date in it), 2=bad configuration.
    """
    from ..audit import compute_missing_settled_dates
    from ..paths import ResultsDirNotConfigured, resolve_results_dir

    creds, _schedule_cfg = context.load_creds_and_schedule()
    try:
        results_dir = resolve_results_dir(creds)
    except (ResultsDirNotConfigured, AttributeError) as exc:
        # AttributeError: paths may be any JSON shape; a bare string must
        # exit as bad configuration, not with a traceback.
        print(f"FAIL: {exc}")
        return 2
    canonical = results_dir / "cleared_orders_cleaned.csv"

    result = compute_missing_settled_dates(canonical, window_days=args.window)

    print(f"Canonical CSV : {canonical}")
    if result.get("message"):
        print(result["message"])
        # No file, or no readable settled date in it, is not a clean
        # audit: nothing was checked.
        return 1

    print(f"Audit window  : {result['window_start']} .. {result['window_end']}")
    print(f"Data range    : {result['earliest']} .. {result['latest']}")
    days_stale = result.get("days_stale")
    if days_stale:
        print(f"Data is STALE : newest row is {days_stale} day(s) old")
    missing = result.get("missing_ranges") or []
    if not missing:
        print("No missing settled-date gaps found in the audit window.")
        return 0

    print(f"Missing days  : {result['num_missing']}")
    for r in missing:
        print(f"  - {r['start']} .. {r['end']} ({r['days']} day(s))")
    omitted = result.get("ranges_omitted") or 0
    if omitted:
        print(f"  ... and {omitted} more range(s) not listed")
    first = missing[0]
    print(
        "A day with no bets also shows here. To download a range again, e.g. "
        "the first:\n"
        f"  betfair-results backfill --from {first['start']} --to {first['end']}"
    )
    return 0
