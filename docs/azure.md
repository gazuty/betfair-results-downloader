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
- A filtered unique index is enforced per user to prevent duplicates

## Azure recovery tools

Removed. `azure_remediation.py` held user-scoped recovery helpers — duplicate
audit, scoped backup, UserID normalisation, dedupe and row deletion — but
nothing imported it, there was no CLI surface, and the wrapper scripts that
once called it had already been deleted.

This README previously described it as "fully covered by tests". It was
covered at roughly 3%: two tests, both on `get_scoped_user_id`, against a
module containing uncommitted `DELETE` statements aimed at production. That
sentence was exactly what you would have relied on before running one of
them.

The module is recoverable from git history if the tooling is ever wanted
again — preferably behind a CLI subcommand, and sharing `azure_publish`'s
UserID predicate rather than its own.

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
