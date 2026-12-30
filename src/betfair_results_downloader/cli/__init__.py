"""
Package CLI entry point.

Subcommands:
  auth-test     — cert-based non-interactive login test
  run           — one scheduled download (gap-detect, fetch, enrich, CSV, Azure)
  retry         — run again if the last attempt did not deliver (hourly job)
  backfill      — explicit date-range download
  backfill-commission — read per-market commission for a date range
  racecard      — capture the forward racing card (full racing market names)
  export-market-results — rebuild the dashboard results feed from disk
  seed-venues   — teach the venue store track countries from website names
  backup        — back the working set up now, or verify the backups
  audit         — report missing settled-date gaps in the canonical CSV
  schedule      — install/uninstall/status/logs for the platform scheduled jobs
  dm-report     — render the daily DM report from local CSV results
"""

from __future__ import annotations

import argparse
from collections.abc import Callable

from . import auth, data, download, report, run, schedule
from .parser import build_parser

# One handler per command. Each takes the parsed arguments and returns the
# process exit code.
COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "auth-test": auth.cmd_auth_test,
    "run": run.cmd_run,
    "retry": run.cmd_retry,
    "backfill": download.cmd_backfill,
    "backfill-commission": download.cmd_backfill_commission,
    "racecard": download.cmd_racecard,
    "export-market-results": data.cmd_export_market_results,
    "seed-venues": download.cmd_seed_venues,
    "backup": data.cmd_backup,
    "audit": data.cmd_audit,
    "dm-report": report.cmd_dm_report,
    "schedule": schedule.cmd_schedule,
}


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and run the chosen command; returns its exit code."""
    args = build_parser().parse_args(argv)
    return COMMANDS[args.command](args)
