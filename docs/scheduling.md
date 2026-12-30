# Scheduling

## Quick Start — Scheduled Mode

**Prerequisites:** certificate login must be working (`auth-test` returns 0) and `paths.results_csv_dir` must be set in `credentials.json`.

1. Enable scheduling in `credentials.json`:

   ```json
   "schedule": {
     "enabled": true,
     "timezone": "Australia/Sydney",
     "primary_time": "06:00",
     "retry_times": ["09:00", "19:00", "23:00"]
   }
   ```

2. Test a one-off run:

   ```bash
   python -m betfair_results_downloader run
   ```

3. Install the platform scheduler:

   ```bash
   python -m betfair_results_downloader schedule install
   python -m betfair_results_downloader schedule install-retry      # optional: hourly retry after a failed run
   python -m betfair_results_downloader schedule install-racecard   # optional: hourly racing-name capture
   python -m betfair_results_downloader schedule status
   ```

4. To remove:

   ```bash
   python -m betfair_results_downloader schedule uninstall
   python -m betfair_results_downloader schedule uninstall-retry      # if installed
   python -m betfair_results_downloader schedule uninstall-racecard   # if installed
   ```

## Scheduler timezone and coverage semantics

Scheduled times (`schedule.primary_time`, `schedule.retry_times`) are written into the launchd job and fire in the Mac's own system timezone; `schedule.timezone` is used for deciding which local calendar day a run covers, not for when the job fires. Set the Mac's timezone and `schedule.timezone` to the same zone.

Scheduled runs track:
- *UTC coverage date* for interoperability and auditability
- *scheduler-local coverage date* using `schedule.timezone`
- *latest confirmed settled timestamp* for intraday incremental checkpointing

For `Australia/Sydney`, this means all four scheduled runs can perform real download attempts on the same local day.

State and logs therefore expose both day-level and timestamp-level perspectives:
- Azure ScheduleState stores `LastCoveredDateUtc`, `LastCoveredDateLocal`, `LastCoveredTimezone`, and `LastConfirmedSettledAtUtc`
- local marker files still store both `last_success_local_YYYY-MM-DD.marker` and `last_success_utc_YYYY-MM-DD.marker` for audit visibility
- `run_history.jsonl` records `today_local`, `today_utc`, `schedule_timezone`, `from_dt_utc`, `to_dt_utc`, and `last_confirmed_settled_at_utc`

For an existing Azure `ScheduleState` table, run the schema upgrade if the table was created by an earlier version:

```bash
python scripts/azure_upgrade_schedulestate.py
```

## Platform Notes

### Windows and Linux

Not supported. The `schedule` command works on macOS only.

Task Scheduler, systemd `--user` and cron backends existed but were never
run: this is a single-user macOS tool, and ~1,000 lines of untested
cross-platform code cost more than they bought. `schedule install` and its
siblings now raise a clear error on other platforms.

If you had installed a scheduled job on Windows or Linux with an earlier
version, remove it with the platform's own tooling — `schtasks /Delete /TN
BetfairResultsScheduler`, `systemctl --user disable --now
betfair-results.timer`, or by deleting the `# BETFAIR_RESULTS_SCHEDULER`
line from your crontab. The backends are recoverable from git history if
another platform is ever needed.

### macOS (launchd)

- **Plist location:** `~/Library/LaunchAgents/com.betfair.results.scheduler.plist`, with `com.betfair.results.retry.plist` and `com.betfair.results.racecard.plist` beside it when those jobs are installed
- **Loaded agent:** `launchctl list | grep com.betfair.results`
- **Logs:** `launchd.out.log` and `launchd.err.log`, `racecard.*.log` and `retry.*.log`, in `outputs/` under the repo root or in `schedule.log_dir` when set
- **On sleep/wake:** launchd will run missed jobs when the machine wakes. Later runs are not suppressed by the local success marker, so each wake-triggered scheduled invocation can still perform an incremental catch-up download.
- **When to re-install:** after changing `primary_time`, `retry_times` or `log_dir`, or after moving the repo or its Python environment. Run `schedule install` again (it replaces the loaded job), then `schedule install-retry` if you use it. After a `log_dir`, repo or Python change also run `schedule install-racecard` if you use it. Other changes to `credentials.json` are picked up by the next run.

## Gap Detection Logic

The incremental window is computed in three steps:

1. **Azure `dbo.ScheduleState`** — reads `LastConfirmedSettledAtUtc` for this user from Azure SQL when available.
2. **Canonical CSV** — reads the maximum `settledDate` directly from `cleared_orders_cleaned.csv` in the resolved results directory.
3. **Cold-start fallback** — current scheduler time minus `max_backfill_days`.

In all cases the checkpoint is pulled back by `min_overlap_hours` for safety re-download, then capped at `max_backfill_days` before the current time. This overlap is intended to protect against late-arriving or boundary-timestamp records while remaining safe under CSV dedupe.

## Design summary

- **Source of truth for the incremental checkpoint:** `dbo.ScheduleState.LastConfirmedSettledAtUtc` + canonical CSV fallback
- **Retry pattern:** primary run at user-configured time (default `06:00`) with additional windows at `09:00`, `19:00`, `23:00`; every window performs a real incremental download from the timestamp checkpoint
- **Safety:** four-gate Azure publish model (`enable_azure_sql` + `dry_run=false` + `schedule.publish_to_azure` + `schedule.allow_azure_publish`)
- **Auth:** cert-based only, verified via `auth-test`
- **Concurrency:** run the scheduler on one machine. If a second machine must run, give it its own `results_csv_dir` and its own backup folders, because each backup folder expects a single writer.
- **Backfill:** `python -m betfair_results_downloader backfill --from YYYY-MM-DD --to YYYY-MM-DD` for manual catch-up
