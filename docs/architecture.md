# Architecture

## How a run works

`betfair-results run` performs one scheduled incremental download. The full numbered steps are in the [CLI reference](cli.md#run).

1. Validate credentials, including the `schedule` section.
2. Work out the download window by gap detection, from the latest confirmed settled timestamp (with a canonical CSV fallback and a safety overlap).
3. Download cleared orders using cert-based auth, in chunks.
4. Enrich with market catalogue data. A failure here is not fatal.
5. Write the canonical and snapshot CSVs, then archive old rows and prune old snapshots.
6. Check per-market settlement status and read per-market commission. A failure in either is a warning.
7. Capture the forward racecard. A failure is a warning.
8. Rebuild the results feed. On failure the previous feed is kept.
9. Back up to every configured target. A failure is a warning.
10. Optionally publish to Azure SQL. A failed publish records the run as `partial`.
11. On success, update the schedule state, write audit markers and append to `run_history.jsonl`. Failed runs are recorded there too.

## Features

- **Headless CLI downloader** — `betfair-results run / backfill / audit` with structured logs, idempotent re-runs, and settled-date gap auditing
- **CSV outputs** — canonical file plus dated gzip snapshots, idempotent updates, safe to re-run
- **Data lifecycle management** — automatic snapshot retention, snapshot compression, and yearly archival of old rows keep the results folder small
- **Market metadata enrichment** — cached market catalogue lookups (avoids repeat API calls)
- **Azure SQL publishing** — incremental, non-destructive, multi-gate safety model
- **DM reporting** — net, gross and commission across every sport for today, yesterday and week-to-date (on Sundays: last week, month-to-date and year-to-date), formatted for Slack and printed for an external messenger or posted straight to Slack with `--post-slack`
- **Settlement status gating** — per-market `listMarketBook` status recorded on every run; partially settled outrights are held out of the report until Betfair closes the market
- **Per-market commission tracking** — `listClearedOrders` grouped by market read on every run and backfillable with `backfill-commission`; commission is charged per market, not per bet, so this is the only source for the net figures in the report
- **Non-interactive cert authentication** — `betfairlightweight` cert-based login for headless use
- **CLI entry point** — `betfair-results`, or `python -m betfair_results_downloader`
- **Chunked date-range download** — automatic splitting into safe Betfair settledDateRange windows
- **Scheduled automatic daily downloads** — gap detection, multi-window retry, macOS launchd installer

## Repository Structure

```
src/betfair_results_downloader/
  __main__.py             # `python -m betfair_results_downloader`; hands over to cli
  cli/
    __init__.py           # main(): parses the arguments and calls the command's handler
    parser.py             # Every command and flag
    context.py            # Shared by all commands: credentials loading, logging, argument types
    notify.py             # Slack delivery for alerts and reports
    auth.py               # auth-test
    run.py                # run, retry
    download.py           # backfill, backfill-commission, racecard, seed-venues
    data.py               # backup, export-market-results, audit
    report.py             # dm-report
    schedule.py           # schedule
  config.py               # Typed, strict readers for credentials.json settings
  secrets.py              # Credentials file resolver and validator
  paths.py                # Results and backup directory resolution (fail-loud, no guessing)
  downloader_core.py      # Cleared-orders download, catalogue enrichment, CSV outputs, Azure prep
  csv_utils.py            # Canonical CSV dedupe, lossless market and bet keys
  betfair_net.py          # Transient-failure retry policy and request batching for Betfair calls
  error_text.py           # Short forms of errors, for alerts and run messages
  market_status.py        # Per-market settlement status (partial vs fully settled) via listMarketBook
  commission.py           # Per-market commission (gross, commission, net) via listClearedOrders grouped by market
  racecard.py             # Racecard capture: the full name of every racing market, taken before it runs
  venue_tracks.py         # Which racecard track each racing venue name has meant
  market_names.py         # Website-style market names for the results feed
  irish_courses.py        # Which horse racing meetings are Irish, and how the feed says so
  market_results.py       # The results feed: one row per finished market, net of commission
  azure_publish.py        # Azure SQL incremental sync plan + apply
  azure_common.py         # Shared Azure ODBC connection-string builder and error wording
  slack_notify.py         # Slack delivery with retry (dm-report --post-slack, run alerts)
  backup.py               # One-way backup (snapshots, state bundle, manifest) and its verify
  run_lock.py             # One writing command at a time per results directory
  audit.py                # Settled-date gap analysis (backs the `audit` command)
  scheduler/              # The unattended pipeline
    auth.py               # build_api_client(): cert-based login
    date_windows.py       # chunk_date_range(): safe API windowing
    gap_detector.py       # compute_backfill_window(): Azure checkpoint, CSV fallback, cold start
    runner.py             # run_scheduled() / run_backfill(): the pipeline and its step order
    retry.py              # Hourly retries after a run that did not deliver
    state.py              # ScheduleState read/upsert, JSONL run history, success markers
    time_semantics.py     # Scheduler-local vs UTC "today" resolution
    installers/
      launchd.py          # macOS LaunchAgent plists (run, retry, racecard)
  reporting/              # dm-report generation
    daily_dm_report.py    # Windows, per-sport breakdown, settlement gating, commission/net, text rendering
    breakout.py           # A named subset of bets reported on its own lines
    schema.py             # Cleared-orders normalisation + Betfair event-type → sport labels
    io.py                 # Results CSV discovery and loading

tests/                    # Pytest suite (see CONTRIBUTING.md)
docs/                     # The reference pages listed in the README
scripts/                  # ScheduleState DDL scripts + dm-report shell wrapper
secrets/
  credentials.template.json   # committed seed template
  credentials.json            # git-ignored; copy from the template
  credentials.location.json   # git-ignored; optional pointer to an external credentials file
outputs/                  # Scheduler artifacts: run_history.jsonl, success markers, launchd logs (git-ignored)
```

Data files (canonical CSV, snapshots, archives, and the `.cache/` enrichment and
settlement-status files) live under `paths.results_csv_dir`, not in the repo.

The other reference pages in `docs/` are listed in the [README](../README.md#documentation).
