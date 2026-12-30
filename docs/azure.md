# Azure SQL Publishing

Azure publishing is **opt-in and safe by default**. It requires multiple explicit actions before any database writes can occur.

## Safety gates

All four gates must be open before any row is written to `dbo.MarketResults` (see [Azure Publish Safety Gates — Scheduled Mode](#azure-publish-safety-gates--scheduled-mode)):

1. `user.enable_azure_sql: true` in credentials
2. `user.dry_run: false` in credentials
3. `schedule.publish_to_azure: true`
4. `schedule.allow_azure_publish: true`

If any gate is closed, the run completes as a dry run with no database writes.

## Scope restriction

Azure publishing is restricted in code to:

- **Horse Racing** (`eventTypeId = 7`)
- **Greyhound Racing** (`eventTypeId = 4339`)

Other sports are downloaded and written to CSV but excluded from Azure uploads.

## Incremental sync model

- Sync key: `(UserID, MarketID)`
- Inserts new rows; updates changed rows; **never deletes**
- DB-only rows (present in Azure but not in the current dataset) are left untouched
- The tool does not create an index. Add a unique index on `(UserID, MarketID)` yourself so the database also refuses duplicates

The tool does not create `dbo.MarketResults` either. Create it first, with columns `UserID`, `MarketID`, `Profit` and `Notes`.

## Azure ScheduleState schema maintenance

For a fresh database:

```bash
python scripts/azure_create_schedulestate.py
```

For an existing database created before dual Sydney/UTC scheduler coverage support:

```bash
python scripts/azure_upgrade_schedulestate.py
```

The upgrade is idempotent. It adds:
- `LastCoveredDateLocal`
- `LastCoveredTimezone`
- `LastConfirmedSettledAtUtc`
- `LastSuccessfulDownloadStartedUtc`
- `LastSuccessfulDownloadFinishedUtc`

and backfills legacy rows by copying `LastCoveredDateUtc` into `LastCoveredDateLocal` where needed, with `LastCoveredTimezone` defaulted to `Australia/Sydney` for those backfilled rows.

> **Note:** versions before 0.6.0 shipped a broken upgrade script (the DDL and backfill ran in a single T-SQL batch, so it always failed with `Invalid column name`). If your scheduler logs show `Failed to upsert ScheduleState ... Invalid column name 'LastCoveredDateLocal'`, upgrade and re-run the script — the scheduler otherwise silently falls back to the CSV checkpoint on every run.

## Azure Publish Safety Gates — Scheduled Mode

All four gates must be open for the scheduler to write to Azure SQL:

| Gate | Credential/Config key | Description |
|---|---|---|
| 1 | `user.enable_azure_sql = true` | Master Azure toggle |
| 2 | `user.dry_run = false` | Second safety gate |
| 3 | `schedule.publish_to_azure = true` | Scheduler-level toggle |
| 4 | `schedule.allow_azure_publish = true` | Explicit scheduler opt-in |

If any gate is closed, CSV outputs are written and state is advanced normally, but Azure publishing is skipped with a log message.

## Publishing outputs

The canonical CSV is the source of truth. The optional Azure SQL channel consumes it independently:

- **Azure SQL** (`dbo.MarketResults`) — aggregated market-level results for horse racing and greyhound racing only. Incremental sync via `(UserID, MarketID)` key. Gated by four safety switches.
