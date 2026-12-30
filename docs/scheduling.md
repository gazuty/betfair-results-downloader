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

Scheduled runs now track both:
- *UTC coverage date* for interoperability and auditability
- *scheduler-local coverage date* using `schedule.timezone`
- *latest confirmed settled timestamp* for intraday incremental checkpointing

For `Australia/Sydney`, this means all four scheduled runs can perform real download attempts on the same local day. The scheduler no longer suppresses later runs just because an earlier run succeeded.

State and logs therefore expose both day-level and timestamp-level perspectives:
- Azure ScheduleState stores `LastCoveredDateUtc`, `LastCoveredDateLocal`, `LastCoveredTimezone`, and `LastConfirmedSettledAtUtc`
- local marker files still store both `last_success_local_YYYY-MM-DD.marker` and `last_success_utc_YYYY-MM-DD.marker` for audit visibility
- `run_history.jsonl` records `today_local`, `today_utc`, `schedule_timezone`, `from_dt_utc`, `to_dt_utc`, and `last_confirmed_settled_at_utc`

For existing Azure deployments, run the schema upgrade before enabling this build against production:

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

- **Plist location:** `~/Library/LaunchAgents/com.betfair.results.scheduler.plist`
- **Loaded agent:** `launchctl list | grep com.betfair.results`
- **Logs:** `outputs/launchd.out.log` and `outputs/launchd.err.log` (relative to repo root)
- **On sleep/wake:** launchd will run missed jobs when the machine wakes. Later runs are not suppressed by the local success marker, so each wake-triggered scheduled invocation can still perform an incremental catch-up download.
- **Re-install after credential change:** run `schedule uninstall && schedule install` to pick up updated credentials.

## Gap Detection Logic

The incremental window is computed in three steps:

1. **Azure `dbo.ScheduleState`** — reads `LastConfirmedSettledAtUtc` for this user from Azure SQL when available.
2. **Canonical CSV** — reads the maximum `settledDate` directly from `cleared_orders_cleaned.csv` in the resolved results directory.
3. **Cold-start fallback** — current scheduler time minus `max_backfill_days`.

In all cases the checkpoint is pulled back by `min_overlap_hours` for safety re-download, then capped at `max_backfill_days` before the current time. This overlap is intended to protect against late-arriving or boundary-timestamp records while remaining safe under CSV dedupe.

## History

Automated daily downloads with gap detection, multi-window retry, and a macOS installer shipped across the phased PRs below; the rollout is complete. The table is kept as a map from feature to commit.

| Phase | PR | Status | Delivers |
|---|---|---|---|
| 1.1 | ✅ shipped | `ae53e3e` | Cert-based non-interactive auth (`scheduler/auth.py`), chunked date-range download (`fetch_cleared_orders_df_range`), CLI entry point (`auth-test` implemented), `pyproject.toml` dependency fixes |
| 1.1b | ✅ shipped | `eb928ee` | Documentation overhaul for Phase 1.1 features |
| 1.2 | ✅ shipped | `b65e636` | `schedule` config block, `ScheduleConfig` dataclass, schedule validation in `secrets.py`, `credentials.template.json` updated |
| 2.1 | ✅ shipped | `e744cb5` | `dbo.ScheduleState` DDL script, `scheduler/state.py` (read, upsert, JSONL history, marker files) |
| 2.2 | ✅ shipped | `7741d3a` | Gap detection (`scheduler/gap_detector.py`), headless `runner.py`, `run` and `backfill` CLI subcommands |
| 3.1 | ✅ shipped | `7e1d368` | macOS launchd installer, `schedule install/uninstall/status/logs` subcommands, platform dispatch in `installers/__init__.py` |
| 3.2 | ⛔ removed | `41afba9` | Windows Task Scheduler, Linux systemd --user and cron backends — never run, removed as dead code |

The design in summary:

- **Source of truth for the incremental checkpoint:** `dbo.ScheduleState.LastConfirmedSettledAtUtc` + canonical CSV fallback
- **Retry pattern:** primary run at user-configured time (default `06:00`) with additional windows at `09:00`, `19:00`, `23:00`; every window performs a real incremental download from the timestamp checkpoint (day-level skip suppression was retired with the intraday checkpoint redesign)
- **Safety:** four-gate Azure publish model (`enable_azure_sql` + `dry_run=false` + `schedule.publish_to_azure` + `schedule.allow_azure_publish`)
- **Auth:** cert-based only, verified via `auth-test`
- **Concurrency:** one scheduler machine owns the working set. (The old two-machine claim rested on both machines rewriting the same OneDrive canonical with `betId` dedupe; since the working set moved to local disk, a second machine would hold a divergent canonical. If a second machine must run, give it its own `results_csv_dir` **and its own `backup_dir`** — the backup copier assumes a single writer per backup directory.)
- **Backfill:** `python -m betfair_results_downloader backfill --from YYYY-MM-DD --to YYYY-MM-DD` for manual catch-up
