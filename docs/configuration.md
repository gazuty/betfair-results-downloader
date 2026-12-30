# Configuration Reference

Full annotated `credentials.json` schema. Fields marked **required** are mandatory for the feature they belong to; fields marked were added for cert login.

## `betfair` (required)

| Field | Type | Default | Required | Notes |
|---|---|---|---|---|
| `username` | string | — | ✅ | Betfair Exchange account username |
| `password` | string | — | ✅ | Betfair Exchange account password |
| `app_key` | string | — | ✅ | Registered Betfair app key |
| `certs_dir` | string | `""` | Only for `auth-test` / scheduled mode | Path (`~` is expanded) to a directory containing `client-2048.crt` and `client-2048.key` |

## `user` (required)

| Field | Type | Default | Required | Notes |
|---|---|---|---|---|
| `user_id` | string | `"YourUserName"` | ✅ | Display name used in logs |
| `db_user_id` | string | `""` | Only if publishing to Azure | UserID key for the `MarketResults` table. Publishing is refused without it; `user_id` is not used in its place |
| `enable_azure_sql` | bool | `false` | ✅ | Master toggle for Azure publishing |
| `dry_run` | bool | `true` | ✅ | Second safety gate — must be `false` to actually write to DB |
| `snapshot_retention_days` | integer | `14` | Optional | Number of dated snapshot files to keep; older snapshots are deleted after each run. Set to `0` to disable pruning |
| `compress_snapshots` | bool | `true` | Optional | Write dated snapshots as gzip (`.csv.gz`, ~18× smaller). The canonical CSV is always uncompressed. Backups copy compressed snapshots only, so leave this on if you set a backup folder |
| `canonical_archive_months` | integer | `12` | Optional | Rows settled longer ago than this move from the canonical CSV into yearly `cleared_orders_archive_YYYY.csv.gz` files after each run. Set to `0` to disable archival |

> **Note:** downloads always fetch *all* settled orders on the account; sport
> filtering happens only at Azure-publish time, which is fixed in code to
> Horse Racing (7) and Greyhound Racing (4339). The former
> `days` / `include_horses` / `include_greyhounds` fields were GUI-era
> settings with no remaining effect and have been removed (they are ignored
> if still present in an old credentials file).

## `paths` (required)

| Field | Type | Required | Notes |
|---|---|---|---|
| `results_csv_dir` | string | **Required** | Path to where canonical and snapshot CSVs are written (`~` is expanded). Use a **local, non-cloud-synced** directory such as `~/BetfairData` — cloud sync eviction corrupted reads of the canonical twice. When empty, the run fails loudly; the old OneDrive-guessing fallback was removed. |
| `backup_dir` | string | Optional | One-way disaster-recovery copy target (e.g. a cloud-synced folder). At the end of each successful run it receives the compressed snapshots, the yearly archives, a dated bundle of the stores and a manifest (see [Backups](outputs.md#backups)). Backup failures warn (to Slack) but never fail the run. A run never reads anything back from it. |
| `backup_dirs` | list of strings | Optional | Further copy targets, each treated like `backup_dir`. Two folders synced by two different services are two independent copies; one failing does not stop the other. |
| `backup_extra_files` | list of strings | Optional | Files outside `results_csv_dir` to carry in the state bundle (a spreadsheet or master file another tool keeps, the run history). A listed file that is missing is reported as a ⚠️ warning; the rest is still backed up. |
| `backup_retention` | object | Optional | How many dated copies each target keeps: `{"daily": 7, "weekly": 8, "monthly": 12}` keeps the newest 7 dates, the last copy of each of the latest 8 weeks and of each of the latest 12 months. Unset keeps the newest `user.snapshot_retention_days` dates only, as before. An object with every tier at zero (or `{}`) never prunes. Yearly archives are never pruned. |

## `schedule` (optional — for scheduled automatic downloads)

The timezone, limits and flags in this block are read by every `run` and `backfill`, and are checked whether or not `schedule.enabled` is set. `primary_time` and `retry_times` are used only by `betfair-results schedule install`, which refuses a bad one; with `schedule.enabled` false a download only warns about them. `schedule.enabled` adds the check that the certificate files unattended logins need are in `betfair.certs_dir`.

| Field | Type | Default | Notes |
|---|---|---|---|
| `enabled` | bool | `false` | Set `true` once the certificate is in place, so a missing certificate file is reported before a run starts. It does not start or stop scheduled runs; `betfair-results schedule install` and `uninstall` do that |
| `timezone` | string | `"Australia/Sydney"` | IANA timezone for scheduler-local day semantics: it decides which local calendar day a run covers, not when the job fires (e.g. `"America/New_York"`) |
| `primary_time` | string | `"06:00"` | Primary daily run time, `HH:MM` format (fires in the Mac's system timezone, not `timezone`; see [Scheduler timezone](scheduling.md#scheduler-timezone-and-coverage-semantics)) |
| `retry_times` | string[] | `["09:00", "19:00", "23:00"]` | Additional daily windows if primary run was missed or failed |
| `publish_to_azure` | bool | `true` | Whether the scheduler should attempt Azure SQL publishing |
| `allow_azure_publish` | bool | `false` | Explicit second gate for scheduler Azure writes (see [Safety Gates](azure.md#azure-publish-safety-gates--scheduled-mode)) |
| `max_backfill_days` | int | `90` | Maximum days to back-fill in a single run; 1 to 365 |
| `chunk_days` | int | `30` | Betfair API window size in days; 1 to 90 |
| `min_overlap_hours` | int | `2` | Hours to rewind before the last confirmed settled timestamp for safety overlap |
| `log_dir` | string | `""` | Directory for `run_history.jsonl`, `last_success_local_*.marker`, and `last_success_utc_*.marker` files (defaults to `outputs/` when empty) |

## `azure_sql` (required only if `user.enable_azure_sql = true`)

| Field | Type | Default | Notes |
|---|---|---|---|
| `server` | string | — | Azure SQL server hostname |
| `database` | string | — | Database name |
| `username` | string | — | SQL auth username |
| `password` | string | — | SQL auth password |
| `driver` | string | `"ODBC Driver 18 for SQL Server"` | ODBC driver name as installed locally |
| `port` | integer | `1433` | Optional |

## Full example

```json
{
  "betfair": {
    "username": "jo.bloggs",
    "password": "hunter2!",
    "app_key": "AbCdEfGhIjKlMnOp",
    "certs_dir": "~/.betfair/certs"
  },
  "user": {
    "user_id": "JoBloggs",
    "db_user_id": "JoBloggs",
    "enable_azure_sql": false,
    "dry_run": true,
    "snapshot_retention_days": 14,
    "compress_snapshots": true,
    "canonical_archive_months": 12
  },
  "paths": {
    "results_csv_dir": "~/BetfairData",
    "backup_dir": "/Users/me/CloudDriveA/betfair-backup",
    "backup_dirs": ["/Users/me/CloudDriveB/betfair-backup"],
    "backup_extra_files": ["/Users/me/reports/master.csv"],
    "backup_retention": {"daily": 7, "weekly": 8, "monthly": 12}
  },
  "azure_sql": {
    "server": "myserver.database.windows.net",
    "database": "BettingResults",
    "username": "sqladmin",
    "password": "...",
    "driver": "ODBC Driver 18 for SQL Server"
  }
}
```

The tracked template lives at [`secrets/credentials.template.json`](../secrets/credentials.template.json) — copy it to `secrets/credentials.json` (or an external path referenced by `credentials.location.json`) and fill it in.
