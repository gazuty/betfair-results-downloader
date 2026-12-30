"""The argument parser for every command."""

from __future__ import annotations

import argparse

from . import context


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="betfair-results",
        description="Betfair Results Downloader — CLI entry point.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    sub.add_parser(
        "auth-test",
        help="Test cert-based non-interactive Betfair login and report the outcome.",
    )
    rn = sub.add_parser(
        "run",
        help="Run one scheduled download (gap-detect, fetch, enrich, CSV, optional Azure).",
    )
    # Announcing is the default here, unlike dm-report: this is the unattended
    # job, so silence is the wrong default when something goes wrong.
    rn.add_argument(
        "--no-post-slack",
        dest="post_slack",
        action="store_false",
        help="Do not announce failures to Slack (announcing is the default).",
    )
    rn.set_defaults(post_slack=True)
    bf = sub.add_parser(
        "backfill",
        help="Manual backfill for an explicit date range.",
    )
    bf.add_argument(
        "--from",
        dest="from_date",
        metavar="YYYY-MM-DD",
        help="Inclusive start date, a UTC day (required)",
    )
    bf.add_argument(
        "--to",
        dest="to_date",
        metavar="YYYY-MM-DD",
        help="Inclusive end date, a UTC day (required)",
    )
    bc = sub.add_parser(
        "backfill-commission",
        help="Read per-market commission for an explicit settled-date range into the commission store.",
    )
    bc.add_argument(
        "--from",
        dest="from_date",
        metavar="YYYY-MM-DD",
        help="Inclusive start date, a UTC day (required)",
    )
    bc.add_argument(
        "--to",
        dest="to_date",
        metavar="YYYY-MM-DD",
        help="Inclusive end date, a UTC day (required)",
    )
    rt = sub.add_parser(
        "retry",
        help="Run the scheduled download again if the last attempt did not deliver.",
    )
    rt.add_argument(
        "--no-post-slack",
        dest="post_slack",
        action="store_false",
        help="Do not announce the outcome to Slack (announcing is the default).",
    )
    rt.set_defaults(post_slack=True)
    sub.add_parser(
        "racecard",
        help="Capture the forward racing card so racing markets keep their full names.",
    )
    sub.add_parser(
        "export-market-results",
        help="Rebuild the dashboard results feed from the files on disk (no API calls).",
    )
    sv = sub.add_parser(
        "seed-venues",
        help="Teach the venue store which track (and country) each racing venue "
        "name means, from a CSV of website-style market names (no API calls).",
    )
    sv.add_argument(
        "--from-names",
        required=True,
        metavar="CSV",
        help="CSV with a column of names like "
        "'Horse Racing / Ascot (AUS) 14th Nov : R7 1200m Hcp'.",
    )
    sv.add_argument(
        "--column",
        default="Market",
        help="The column holding the names (default: Market).",
    )
    bk = sub.add_parser(
        "backup",
        help="Back the working set up to the configured destinations now "
        "(no API calls), or verify what they hold.",
    )
    bk.add_argument(
        "--verify",
        action="store_true",
        help="Read each destination back and check every file against its "
        "manifest instead of backing up.",
    )
    au = sub.add_parser(
        "audit",
        help="List the UTC days in the canonical CSV on which no bet settled "
        "(a day without bets shows the same as a day never downloaded).",
    )
    au.add_argument(
        "--window",
        type=context.positive_int,
        default=90,
        metavar="DAYS",
        help="Audit window in days back from today (default: 90)",
    )
    dm = sub.add_parser(
        "dm-report",
        help="Render the daily DM report from local results CSV.",
    )
    dm.add_argument(
        "--at",
        metavar="YYYY-MM-DDTHH:MM[:SS][+TZ]",
        help="Optional report timestamp override in ISO-8601. Naive values are treated as Australia/Sydney time.",
    )
    dm.add_argument(
        "--csv",
        metavar="PATH",
        help="Optional explicit CSV path. Defaults to the best discovered cleared-orders CSV in paths.results_csv_dir.",
    )
    dm.add_argument(
        "--show-source",
        action="store_true",
        help="Print the source CSV path before the report body.",
    )
    dm.add_argument(
        "--post-slack",
        action="store_true",
        help="Also post the report (or the failure reason) to Slack.",
    )
    sch = sub.add_parser(
        "schedule",
        help="Install, remove, or inspect the platform scheduled job.",
    )
    sch.add_argument(
        "action",
        choices=[
            "install",
            "uninstall",
            "install-racecard",
            "uninstall-racecard",
            "install-retry",
            "uninstall-retry",
            "status",
            "logs",
        ],
    )
    sch.add_argument(
        "--time",
        type=context.hh_mm,
        metavar="HH:MM",
        help="Override primary_time for this install (e.g. 07:00)",
    )
    sch.add_argument(
        "--retries",
        type=context.hh_mm_list,
        metavar="HH:MM,...",
        help="Override retry_times (comma-separated, e.g. 10:00,20:00)",
    )
    sch.add_argument(
        "--tail",
        type=context.positive_int,
        default=50,
        help="Number of log lines to show for 'logs' action (default: 50)",
    )

    return parser
