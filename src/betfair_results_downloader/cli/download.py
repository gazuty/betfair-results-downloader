"""Commands that fetch from Betfair or seed a store: ``backfill``, ``backfill-commission``, ``racecard``, ``seed-venues``."""

from __future__ import annotations

import argparse
import contextlib

from . import context


def cmd_backfill(args: argparse.Namespace) -> int:
    """
    Manual backfill for an explicit date range.

    Downloads/enriches/writes CSV for [--from, --to]. Does not update
    scheduler coverage dates (UTC or local) or write a success marker.

    Exit codes: 0=success, 1=failure or a partial result (for example the
    CSV was written but the Azure publish failed), 2=bad arguments or
    configuration. ``run`` treats a partial result the same way.
    """
    from datetime import date

    context.configure_logging()

    if not args.from_date or not args.to_date:
        print("FAIL: --from and --to are required for backfill.")
        return 2

    try:
        from_date = date.fromisoformat(args.from_date)
        to_date = date.fromisoformat(args.to_date)
    except ValueError as e:
        print(f"FAIL: invalid date format (expected YYYY-MM-DD): {e}")
        return 2

    creds, schedule_cfg = context.load_creds_and_schedule(validate=True)

    from ..scheduler.runner import run_backfill

    result = run_backfill(creds, schedule_cfg, from_date, to_date)

    if result.ok and result.status == "success":
        print(f"OK ({result.status}): {result.message}")
        return 0

    label = "PARTIAL" if result.ok else "FAIL"
    print(f"{label} ({result.status}): {result.message}")
    for err in result.errors:
        print(f"  - {err}")
    return 1


def cmd_backfill_commission(args: argparse.Namespace) -> int:
    """
    One-off read of per-market commission for an explicit settled-date range.

    Reads grouped-by-market cleared orders for [--from, --to] and upserts
    them into ``<results_csv_dir>/.cache/market_commission.csv``. Touches
    nothing else: no bets are downloaded, the canonical is not rewritten,
    and Azure is not involved.

    Exit codes: 0=success, 1=failure, 2=bad arguments or configuration.
    """
    from datetime import date, datetime, timedelta, timezone

    context.configure_logging()

    if not args.from_date or not args.to_date:
        print("FAIL: --from and --to are required for backfill-commission.")
        return 2
    try:
        from_date = date.fromisoformat(args.from_date)
        to_date = date.fromisoformat(args.to_date)
    except ValueError as e:
        print(f"FAIL: invalid date format (expected YYYY-MM-DD): {e}")
        return 2
    if from_date > to_date:
        print(f"FAIL: --from ({from_date}) is after --to ({to_date}).")
        return 2

    creds, schedule_cfg = context.load_creds_and_schedule(validate=True)

    from ..commission import (
        DEFAULT_REQUERY_LOOKBACK_DAYS,
        update_market_commission,
    )
    from ..downloader_core import resolve_enrichment_cache_dir
    from ..market_status import (
        load_canonical_market_dates,
        load_market_status,
        resolve_status_path,
    )
    from ..paths import resolve_results_dir
    from ..run_lock import PipelineBusy, pipeline_lock
    from ..scheduler.auth import build_api_client

    today_local = datetime.now().astimezone().date()
    if from_date < today_local - timedelta(days=DEFAULT_REQUERY_LOOKBACK_DAYS):
        # Betfair serves grouped rows for about a year; an older range comes
        # back empty and would otherwise look like a bet-free period.
        print(
            f"WARNING: --from {from_date} is more than "
            f"{DEFAULT_REQUERY_LOOKBACK_DAYS} days ago; Betfair does not serve "
            f"grouped cleared orders that far back, so those days will read as empty."
        )

    from_dt = datetime(
        from_date.year, from_date.month, from_date.day, tzinfo=timezone.utc
    )
    end_day = to_date + timedelta(days=1)
    to_dt = datetime(end_day.year, end_day.month, end_day.day, tzinfo=timezone.utc)
    results_dir = resolve_results_dir(creds)
    cache_dir = resolve_enrichment_cache_dir(results_dir)

    # The lock comes before the login: a scheduled run rewriting the same
    # commission store would lose one side's rows, and a command refused for
    # that reason should not have opened a Betfair session first.
    try:
        with pipeline_lock(results_dir, command="backfill-commission"):
            try:
                client = build_api_client(creds.get("betfair") or {})
            except Exception as exc:
                print(f"FAIL: Betfair authentication failed: {exc}")
                return 1
            try:
                result = update_market_commission(
                    client=client,
                    cache_dir=cache_dir,
                    from_dt=from_dt,
                    to_dt=to_dt,
                    df_status=load_market_status(resolve_status_path(cache_dir)),
                    df_canonical=load_canonical_market_dates(results_dir),
                    chunk_days=schedule_cfg.chunk_days,
                    status_cb=print,
                )
            except Exception as exc:
                print(f"FAIL: commission backfill raised {type(exc).__name__}: {exc}")
                return 1
            finally:
                with contextlib.suppress(Exception):
                    client.logout()
    except PipelineBusy as exc:
        print(f"FAIL: {exc}")
        return 1
    print(f"OK: {result.message}")
    return 0


def cmd_racecard(_args: argparse.Namespace) -> int:
    """
    Capture the forward racing card into the racecard store.

    The hourly job behind this keeps racing names complete between the four
    daily runs: Betfair stops naming a racing market once it settles, so a
    market loaded and run between two runs would otherwise only get the
    fallback name. Deliberately quiet: a failure is printed and exits 1 but
    does not post to Slack, because every run captures too and announces
    its own failure, and an hourly alert would bury the ones that matter.

    Exit codes: 0=success, 1=failure, 2=bad configuration.
    """
    context.configure_logging()

    creds, _schedule_cfg = context.load_creds_and_schedule(validate=True)

    from ..downloader_core import resolve_enrichment_cache_dir
    from ..paths import resolve_results_dir
    from ..racecard import bet_market_keys_on_disk, update_racecard
    from ..scheduler.auth import build_api_client

    results_dir = resolve_results_dir(creds)
    cache_dir = resolve_enrichment_cache_dir(results_dir)
    try:
        bet_market_keys = bet_market_keys_on_disk(results_dir)
    except Exception as exc:
        print(
            f"FAIL: cannot tell which markets were bet on, so the racecard "
            f"store is left as it is ({type(exc).__name__}: {exc})"
        )
        return 1
    try:
        client = build_api_client(creds.get("betfair") or {})
    except Exception as exc:
        print(f"FAIL: Betfair authentication failed: {exc}")
        return 1
    try:
        result = update_racecard(
            client=client,
            cache_dir=cache_dir,
            bet_market_keys=bet_market_keys,
        )
    except Exception as exc:
        print(f"FAIL: racecard capture raised {type(exc).__name__}: {exc}")
        return 1
    finally:
        with contextlib.suppress(Exception):
            client.logout()
    if result.venue_warning:
        # The capture itself is saved, but the hourly job must not report
        # success while the venue store is failing every hour.
        print(f"FAIL: {result.message}")
        return 1
    print(f"OK: {result.message}")
    return 0


def cmd_seed_venues(args: argparse.Namespace) -> int:
    """
    Teach the venue store which track each racing venue name means, from a
    CSV of website-style market names ("Horse Racing / Ascot (AUS) 14th Nov
    : R7 1200m Hcp"), such as a Betfair "Betting P&L" download.

    The feed names a settled racing market from a bare venue, and takes the
    country from what the racecard has shown for that venue. A new store
    only knows the venues raced since it began; this fills in the rest.
    Nothing is downloaded, and the next run's feed uses the result.

    Exit codes: 0=success, 1=failure, 2=bad configuration.
    """
    import pandas as pd

    creds, _schedule_cfg = context.load_creds_and_schedule()

    from ..downloader_core import resolve_enrichment_cache_dir
    from ..paths import ResultsDirNotConfigured, resolve_results_dir
    from ..racecard import seed_venue_tracks

    try:
        cache_dir = resolve_enrichment_cache_dir(resolve_results_dir(creds))
    except (ResultsDirNotConfigured, AttributeError):
        print("FAIL: paths.results_csv_dir is not configured in credentials.json")
        return 2
    try:
        names = pd.read_csv(args.from_names, dtype=str, usecols=[args.column])
    except (OSError, ValueError) as exc:
        # ValueError: no such column, or not a CSV at all.
        print(f"FAIL: could not read names ({type(exc).__name__}: {exc})")
        return 1
    try:
        found, added = seed_venue_tracks(cache_dir, names[args.column])
    except (OSError, ValueError) as exc:
        print(f"FAIL: venue store not updated ({type(exc).__name__}: {exc})")
        return 1
    print(
        f"OK: {found:,} venue-to-track pairing(s) in {len(names):,} name(s); "
        f"{added:,} new to the store."
    )
    return 0
