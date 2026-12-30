# Troubleshooting

## Downloads

- **"… did not start: the pipeline lock … is held by pid N (command, started …)"** — another downloader command is writing the same results directory. `run`, `retry`, `backfill`, `backfill-commission`, `backup` (not `backup --verify`) and `export-market-results` take one lock between them (`<results_csv_dir>/.pipeline.lock`) so they cannot overwrite each other's files. Wait for the named command to finish and run yours again. `run` waits up to ten minutes before failing this way, whether launchd or a person started it, and the next scheduled run then covers the same window. The lock is released when its process exits, however it exits, so there is never a stale lock to delete.
- **A Slack alert ends "(truncated; full text in the log)" or names only an error code** — alerts carry a short form of each error (the Betfair call and its error code). The request parameters and the full response are in `outputs/launchd.err.log` (or `outputs/retry.err.log` for a retry), on the line after the warning: "Full error for the warning above".
- **"Failure N of 6 in a row; it will be retried on the hour"** — the run did not deliver and the hourly `retry` job will try again. After the sixth the alert says retries have stopped; the next scheduled run is then the next attempt, and one success re-arms them. If the alert says the retry job is not installed, run `schedule install-retry`.
- **"Disk critically low" / "⚠️ Disk low"** — `run`, `retry` and `backfill` refuse to start with less than 2 GB free where the results are kept, and warn below 10 GB. Free some space and run again.
- **Credentials not found** — check that `secrets/credentials.json` (or the path in `credentials.location.json`) exists and contains valid JSON.
- **"Enriched metadata from cache only (API returned 0)"** — expected for already-settled markets; enrichment falls back to the cache.
- **Azure publish silently skipped** — verify all four safety gates are open (see [Azure SQL Publishing](azure.md#azure-sql-publishing)).
- **"Azure publish failed: … the ODBC driver could not load OpenSSL 3"** (macOS) — Microsoft's ODBC Driver 18 loads OpenSSL from Homebrew's unversioned `opt/openssl` directory and supports OpenSSL 1.0, 1.1 and 3.0 only. When a `brew upgrade` makes `openssl` a newer version, every Azure connection fails with SQLSTATE 08001. `schedule install` and `schedule install-retry` guard against this by writing `DYLD_LIBRARY_PATH=<Homebrew>/opt/openssl@3/lib` into the job, and say so when they do; jobs installed before this guard existed need reinstalling once, and `schedule status` shows on its `odbc openssl` lines which installed jobs carry the setting, and says when a job's directory has lost OpenSSL 3 (`brew reinstall openssl@3`) or belongs to the other architecture's Homebrew (reinstall the job). Only the Homebrew that matches the Python's architecture is used. If the alert instead says OpenSSL 3 could not be loaded *from* a directory, the job is already guarded and OpenSSL 3 itself has gone: `brew reinstall openssl@3`. A command run by hand from a shell has no such setting: run `brew link --force openssl@3`, or prefix the command with `DYLD_LIBRARY_PATH="$(brew --prefix)/opt/openssl@3/lib"`. Nothing is lost while it fails, because the publish is a diff against the database and catches up on the next success.
- **"⚠️ Market settlement status check failed" on a run** — `listMarketBook` was unreachable; the run still succeeded and the next run re-checks. Until then `dm-report` counts that window's markets as final (its pre-gating behaviour).
- **"⚠️ Commission read failed" on a run** — `listClearedOrders` (grouped by market) was unreachable or raised; the run still succeeded, and later runs re-read the missed markets by id (every market settled in the last fortnight with no row in the store, up to 2,000 per run). Until then `dm-report` shows that window's markets as commission unknown rather than guessing a figure.
- **After upgrading, run `backfill-commission --from <a date up to a year ago> --to <today>` once** (or from the start of the canonical) — the commission store starts empty, so every historical section would otherwise read "Commission unknown" until each market's window happens to be re-read naturally.

## Reports

- **A market sits in "Pending" for weeks** — expected for outrights (tournament winners, season markets): Betfair settles losers early and the market only closes at the final. Inspect `<results_csv_dir>/.cache/market_settlement_status.csv`; `status` OPEN with `activeRunners > 0` confirms it. The run log's "Oldest pending market first seen N day(s) ago" line tracks it.
- **"⚠️ Data may be stale"** — the newest settled bet is 12 or more hours old. Either nothing has settled or the downloader has stopped; check `schedule status` and `schedule logs`.
- **A sport line appears one day and not the next** — only sports with a settlement in the window get a line; Horses and Greyhounds are always shown.
- **"⚠️ N bet rows have an unreadable profit (counted as $0.00); oldest settled <date>"** — that many rows in the canonical have a profit that is blank or not a number, so every total that includes them is off by their real amount. The canonical is damaged at those rows; re-download their dates with `backfill` (rows are replaced by `betId`).
- **Yesterday differs between the 6:00 AM and 7:35 PM reports** — it should not; both cover the same closed day. A difference means a market closed in between and was counted on its close day, or a late download filled in yesterday's rows.
- **"Commission unknown for N markets" in a section** — those markets have no trustworthy row yet in `<results_csv_dir>/.cache/market_commission.csv`: either nothing has been read for them, or they were only read before they closed (a partially settled market reports commission `0.0` until it closes). They are counted as $0.00 commission until the next run re-reads them; run `backfill-commission` to fill the gap immediately instead of waiting.

## Cert authentication

See the [Cert Enrollment Troubleshooting table](setup.md#troubleshooting).

## Python environment

- **`pyodbc` import fails on macOS** — install the ODBC driver first: `brew install unixodbc` then `brew tap microsoft/mssql-release && brew install msodbcsql18`. Only required if using Azure publishing.
- **`ModuleNotFoundError: betfair_results_downloader`** — run `pip install -e .` from the repo root with your venv activated.
