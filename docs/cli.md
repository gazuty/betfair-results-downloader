# CLI Reference

The package has a command-line entry point:

```bash
python -m betfair_results_downloader <command> [options]
```

Or, after `pip install -e .`, the console script:

```bash
betfair-results <command> [options]
```

## `auth-test`

Verifies that cert-based non-interactive Betfair login works with your current `credentials.json`. Loads credentials via the standard resolver, attempts `client.login()` using the cert pair at `betfair.certs_dir`, and reports the outcome with all secrets masked.

```bash
python -m betfair_results_downloader auth-test
```

Exit codes: `0` success · `1` login failed, or `certs_dir` or a certificate file is missing · `2` `credentials.json` is missing or unreadable.

See [Betfair Certificate Enrollment — Step 4](setup.md#step-4--verify-with-auth-test) for example output and troubleshooting.

## `run`

Runs one scheduled incremental download.

```bash
python -m betfair_results_downloader run
```

**What it does:**

1. Validates credentials up front (including the `schedule` section) and exits with the collected errors on bad configuration.
2. Computes the incremental download window via gap detection (see [Gap Detection](scheduling.md#gap-detection-logic)).
3. Uses the latest confirmed settled timestamp as the primary checkpoint, with canonical CSV fallback and a configurable safety overlap.
4. Downloads cleared orders using cert-based auth (chunked by `schedule.chunk_days`; chunk windows are half-open and contiguous so no instant falls between chunks).
5. Enriches with market catalogue (uses cache, timeout retry; enrichment failure is non-fatal — CSVs are still written).
6. Writes canonical + gzip snapshot CSVs, archives rows older than `user.canonical_archive_months`, and prunes snapshots beyond `user.snapshot_retention_days`.
7. Checks per-market settlement status via `listMarketBook` and updates `<results_csv_dir>/.cache/market_settlement_status.csv` — this is what lets `dm-report` hold back partially settled outrights (see [Enrichment cache](outputs.md#enrichment-cache-results_csv_dircache) and `docs/dm-reporting.md`). Non-fatal: a failure is announced as a warning and the run continues, with the report treating that window's markets as fully settled until the next run re-checks them.
8. Reads per-market commission via `listClearedOrders` (grouped by market) for the run's window, plus a re-query of every market ever seen pending whose figure is not yet final, and updates `<results_csv_dir>/.cache/market_commission.csv` — this is what lets `dm-report` show commission and net alongside gross (see [Enrichment cache](outputs.md#enrichment-cache-results_csv_dircache) and `docs/dm-reporting.md`). Non-fatal: a failure is announced as a warning and the run continues, with the report showing that window's markets as commission unknown until a later run re-reads them (recent markets missing from the store are re-read by id on every run).
9. Captures the forward racecard (see [`racecard`](#racecard)) so racing markets settling before the next run keep their full names. Non-fatal: a failure is announced as a warning.
10. Rebuilds the results feed (`market_results.csv` and its meta, see [Outputs](outputs.md#outputs)) from the files the steps above left on disk. Non-fatal: on failure, or when this run's settlement-status check failed, the previous feed is kept and the run carries a warning.
11. Backs up to every configured target (see [Backups](outputs.md#backups)). Skipped when the download returned no rows. Non-fatal: a failure is a warning.
12. Optionally publishes to Azure SQL (see [Azure Publish Safety Gates — Scheduled Mode](azure.md#azure-publish-safety-gates--scheduled-mode)). A failed publish records the run as `partial`, never as published.
13. On success: upserts `dbo.ScheduleState` with both UTC and scheduler-local coverage dates plus the latest confirmed settled timestamp (monotonic — an empty download keeps the previous checkpoint), writes audit markers, appends to `run_history.jsonl`. Failed runs are also recorded in `run_history.jsonl`.

`run` posts to Slack when it fails, is partial, succeeds with a warning, or recovers after failures. `--no-post-slack` turns that off for this run. Slack settings: see [Direct Slack delivery](dm-reporting.md#direct-slack-delivery).

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

Output: structured log lines to stdout (human-readable, one-per-event format).

## `retry`

Runs the scheduled download again when the last attempt did not deliver, and does nothing otherwise. It backs an hourly job, so a failure at 19:00 is tried again at 20:00, 21:00 and so on, not left until the next scheduled run:

```bash
python -m betfair_results_downloader retry
python -m betfair_results_downloader schedule install-retry   # on the hour, every hour without a scheduled run
```

- **What counts as not delivering:** the run failed or was partial, or it succeeded but the settlement-status check, the commission read or the results-feed rebuild failed. A racecard, disk or backup warning alone does not ask for a retry.
- **When it stops:** after six failures in a row. Scheduled runs still happen, and the first success of any run re-arms the retries.
- **Where the state lives:** each attempt records `retry_wanted` in `run_history.jsonl`; the count is the run of trailing records that asked. Manual backfills are ignored. A scheduled run that cannot even load its configuration records a failed attempt in the default `outputs/` (a custom `schedule.log_dir` is unknown at that point, so such an installation gets no retry for that one failure).
- **Unwritable history:** the six-in-a-row limit is counted from `run_history.jsonl`. Before it runs the pipeline a retry writes a "started" record to that file and flushes it to disk; if that fails (a full or read-only log directory) the retry does not run. Scheduled runs continue, and their alert says when an attempt could not be recorded.
- **Overlap:** after a wake launchd can start a scheduled run and a retry together. Each does everything under the pipeline lock, from the disk check and the download window to the history record. A retry does not wait for the lock: if another command holds it the retry stands down, and once it does hold the lock it checks the history again before anything else. A scheduled run that waited behind a retry works out its window afterwards, so it picks up where the retry stopped instead of downloading the same window twice.
- **Hours:** the job stays out of every hour that has a scheduled run, read from the installed scheduler job as well as the configuration. Reinstall it (`schedule install-retry`) after changing the scheduled times.
- **Alerts:** each failed attempt posts one short alert saying which failure in a row it is and whether another retry follows; a success after failures posts one "recovered" message. Most hours the command exits at once without logging in to Betfair and posts nothing. `--no-post-slack` turns alerts off.

Exit codes: `0` = nothing to do, or success · `1` = failure · `2` = bad configuration (not posted to Slack: the scheduled run announces that).

## `backfill`

Downloads an explicit date range. It does not write the Azure `ScheduleState` checkpoint. Without Azure the checkpoint is the newest settled date in the canonical CSV, so a backfill of recent days can move it.

```bash
python -m betfair_results_downloader backfill --from YYYY-MM-DD --to YYYY-MM-DD
```

Both `--from` and `--to` are required and inclusive (the final day is covered
through to midnight). The dates are UTC days. Azure publish gates apply.

Exit codes: `0` = success · `1` = failure, or a partial result such as CSV written but Azure publish failed · `2` = bad arguments or configuration.

## `backfill-commission`

One-off read of per-market commission for an explicit settled-date range. Reads `listClearedOrders` grouped by market for `[--from, --to]` and upserts the results into `<results_csv_dir>/.cache/market_commission.csv`. Downloads no bets, rewrites nothing else, and does not touch Azure.

```bash
python -m betfair_results_downloader backfill-commission --from YYYY-MM-DD --to YYYY-MM-DD
```

Both `--from` and `--to` are required and inclusive. Grouped rows are available for about a year back, so a fresh install can backfill the whole canonical — see [Troubleshooting](troubleshooting.md#downloads) for the recommended one-off command after upgrading.

Exit codes: `0` = success · `1` = failure · `2` = bad arguments or configuration.

## `racecard`

Captures the full website name of every racing market starting in the next 30 hours ("Horse Racing / Morphettville (AUS) 14th Nov : R7 1200m Hcp") into `<results_csv_dir>/.cache/racecard.csv`. Betfair stops naming a racing market once it settles (in a live check `listMarketCatalogue` returned no settled racing market, even 2–6 hours after settlement), and `itemDescription` only gives "18:01 Morphettville" / "Win". So the names have to be taken before the race. Every `run` captures too. This command backs an hourly job that keeps names complete between the four daily runs:

```bash
python -m betfair_results_downloader racecard
python -m betfair_results_downloader schedule install-racecard   # hourly at :30
```

A failure exits `1` and prints the reason. It does not post to Slack: each run captures as well and announces its own failure.

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

## `backup`

Backs the working set up to every `paths.backup_dir` / `paths.backup_dirs` target now, or with `--verify` reads each target back and checks it. Every run backs up already; the command is for the first backup to a new target and for an occasional restore check. It makes no Betfair calls.

```bash
python -m betfair_results_downloader backup            # back up now
python -m betfair_results_downloader backup --verify   # check what the targets hold
```

`--verify` fails a target whose last backup left something undelivered, and requires every file in the target's manifest to be present with the recorded size and SHA-256 and to decompress to the end, and prints the manifest's timestamp, which is when a backup last reached that folder. An order snapshot or archive the manifest does not list (one put there before manifests existed) is printed as a `note:` when it decompresses to the end, and does not fail the check; a state bundle the manifest does not list still does. It reads every backed-up byte, so on a cloud folder it downloads them. Run it while no backup is writing: it takes no lock, and a file replaced part-way through reads as a mismatch.

Exit codes: `0` = success · `1` = a target is incomplete or failed its check · `2` = bad configuration (including no target configured).

## `seed-venues`

Teaches the venue store (`<results_csv_dir>/.cache/venue_tracks.csv`) which track, and so which country, each racing venue name means, from a CSV of website-style market names such as a Betfair "Betting P&L" download. Every racecard capture adds to the store, so this is for a first install or to fill in venues raced before the store existed: without it a venue stays country `Unknown` in the feed until the racecard next shows it. It makes no Betfair calls, never removes anything, and is safe to repeat. The next run's feed uses the result.

```bash
python -m betfair_results_downloader seed-venues --from-names "BettingPandL.csv"
python -m betfair_results_downloader seed-venues --from-names names.csv --column Name
```

`--column` names the column that holds the market names (default `Market`).

Only racing names with an event date and a plain track or one tagged with a known country count ("Horse Racing / Ascot (AUS) 14th Nov : R7 1200m Hcp"); other sports, pool-bet events and tracks already marked `Unknown` are ignored.

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

## `export-market-results`

Rebuilds the results feed read by a separate dashboard, which is not part of this repo (`market_results.csv` and `market_results.meta.json`, see [Outputs](outputs.md#outputs)) from the files on disk. It makes no Betfair calls. Every run already does this, so the command is for a rebuild after a manual repair or on first install. Because it downloads nothing, it leaves the meta's `lastDownloadUtc` where the last run put it (`null` if no run has stamped the feed yet, in which case the dashboard waits for one): the dashboard judges the feed's age by that, so a rebuild cannot make a stopped downloader look fresh.

```bash
python -m betfair_results_downloader export-market-results
```

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

## `audit`

Reports missing settled-date gaps in the canonical CSV so you know exactly
what to backfill.

```bash
python -m betfair_results_downloader audit [--window DAYS]
```

Scans `cleared_orders_cleaned.csv` in the resolved results directory over the
last `--window` days (default 90, the same as the default
`schedule.max_backfill_days`) and prints the
UTC calendar days on which no bet settled, with a ready-to-run `backfill`
command for the first range. The scan starts at the start of the window, or at
the first row if the data begins inside it, and ends at yesterday.

A day with no bets looks the same as a day that was never downloaded, so the
list shows where to look; it is not proof of a gap.

Exit codes: `0` = report produced, gaps or not · `1` = nothing to audit (no
canonical CSV, or no readable settled date in it) · `2` = bad configuration.

## `dm-report`

Renders the daily DM report from the local results CSV. By default it only prints the final message body to stdout, for an external messenger to deliver. Pass `--post-slack` to have it post the report to Slack itself, so a plain launchd job can deliver it with no agent involved.

```bash
python -m betfair_results_downloader dm-report
```

Optional overrides:

```bash
# Render for a specific Sydney-local or offset-aware timestamp
python -m betfair_results_downloader dm-report --at 2026-06-06T21:00:00+10:00

# Render from a specific CSV and print the source path
python -m betfair_results_downloader dm-report --csv /path/to/cleared_orders_cleaned.csv --show-source
```

Render and post the report to Slack (used by the `com.betfair.results.dmreport`
LaunchAgent):

```bash
python -m betfair_results_downloader dm-report --post-slack
```

`--post-slack` reads `~/.betfair/slack.json` (falling back to a `slack` section
in credentials.json) and posts failures as well as successes, so a broken
scheduled run is announced rather than failing silently. See
`docs/dm-reporting.md` for configuration.

Behavior:

- shows **Today** (from the current day `12:00 AM` Australia/Sydney time), then **Yesterday** (the full previous calendar day), then **Week to date** (from the most recent Sunday `12:00 AM`)
- on **Sundays only**, replaces Week to date with **Last week** (the previous full Sunday-to-Saturday week, since Week to date would only repeat Today) and adds **Month to date** (from the 1st of the current month) and **Year to date** (from 1 January), all Australia/Sydney time
- is written for Slack: bold title and section headings, a bold Total line, and the title and timestamp together on the first line so a push notification says which report it is
- covers **all sports** — Horses and Greyhounds are always shown (even at `$0.00`), followed by one line per other sport with a settlement in the window, ordered by absolute profit
- every line leads with **net**, then gross and commission in brackets — `commission` is what Betfair actually charged the market (read via `listClearedOrders` grouped by market, since commission is a whole-market charge with no per-bet figure to show); the percentage is commission divided by gross profit for that sport and period, shown as `n/a` when gross is zero or a loss, or when any market in that line is commission unknown
- holds markets that Betfair has only partially settled out of every total, and summarizes them in a final "Pending" section instead — see [Settlement status gating](dm-reporting.md#settlement-status-gating)
- when a window has markets with no trustworthy commission figure yet, adds a line saying how many and that they are counted as $0.00 — see [Commission](dm-reporting.md#commission)
- with `report.breakouts` set in `credentials.json`, adds a section per breakout after Pending: a named subset of bets (by event type, side and order type) with bets, winners, gross, estimated commission and net for Today, Yesterday, Week to date, Month to date and Year to date — see [Breakouts](dm-reporting.md#breakouts)
- prefers the exact canonical CSV `cleared_orders_cleaned.csv` when present
- with `--csv PATH`, looks for the settlement status file at `<directory of PATH>/.cache/market_settlement_status.csv` and the commission store at `<directory of PATH>/.cache/market_commission.csv`; either being unreadable is logged and treated as absent
- prints the exact report body intended for user-facing delivery

Exit codes: `0` = success · `1` = the report could not be built, or the Slack post failed · `2` = bad `--at` value or configuration.

See `docs/dm-reporting.md` for the design rationale, the recommended split between launchd downloader cadence and report cadence, and the expected semantics of the 6:00 am versus 7:35 pm report.

## `schedule`

Manages the platform scheduled job that runs `betfair-results run` automatically.

The recommended set-up is:

- use the OS scheduler (for example macOS launchd) for downloader cadence
- use a launchd agent running `dm-report --post-slack` for user-facing DM report cadence (or have an agent of your choice run `dm-report` and deliver the text)

The built-in `schedule` command installs and manages the download jobs; report delivery is scheduled separately, as above.

```bash
python -m betfair_results_downloader schedule install
python -m betfair_results_downloader schedule status
python -m betfair_results_downloader schedule uninstall
python -m betfair_results_downloader schedule logs [--tail N]
python -m betfair_results_downloader schedule install-racecard     # hourly racecard job
python -m betfair_results_downloader schedule install-retry        # hourly retry after a failed run
# Either install replaces a copy that is already loaded, which stops a run in
# progress: reinstall between the scheduled times.
python -m betfair_results_downloader schedule uninstall-racecard
python -m betfair_results_downloader schedule uninstall-retry
```

`schedule logs` shows the end of `run_history.jsonl` and `launchd.err.log`; `--tail` is the number of lines from each (default 50).

Each job is removed by its own action. `schedule uninstall` removes the main scheduler job only and names any other job still installed. The three uninstall actions do not read `credentials.json`, so a job can be switched off even when the configuration is broken, and each exits 1 if launchd still has the job loaded afterwards.

`schedule status` shows the configured and installed run times when the main job is installed (with a warning when they differ), whether the racecard (`com.betfair.results.racecard`) and retry (`com.betfair.results.retry`) jobs are installed and loaded, and which OpenSSL directory the scheduler and retry jobs use.

**Optional install overrides:**

```bash
# Override the primary run time
python -m betfair_results_downloader schedule install --time 07:00

# Override retry windows (comma-separated)
python -m betfair_results_downloader schedule install --time 07:00 --retries 10:00,20:00
```

The Python interpreter used is `sys.executable` (the one running the command), so run from your activated venv to ensure the correct interpreter is embedded in the scheduled job.

Exit codes: `0` = success · `1` = failure (including an unsupported platform) · `2` = bad arguments or configuration (the uninstall actions do not read the configuration).
