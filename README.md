# Betfair Results Downloader

A professional Python application for downloading settled Betfair orders, enriching them with market metadata, writing reliable CSV outputs, and optionally publishing aggregated market-level results to Azure SQL — safe by default.

---

## Features

- **Headless CLI downloader** — `betfair-results run / backfill / audit` with structured logs, idempotent re-runs, and settled-date gap auditing
- **CSV outputs** — canonical file plus dated gzip snapshots, idempotent updates, safe to re-run
- **Data lifecycle management** — automatic snapshot retention, snapshot compression, and yearly archival of old rows keep the results folder small *(new in 0.6.0)*
- **Market metadata enrichment** — cached market catalogue lookups (avoids repeat API calls)
- **Azure SQL publishing** — incremental, non-destructive, multi-gate safety model
- **DM reporting** — net, gross and commission across every sport for today, yesterday and week-to-date (on Sundays: last week, month-to-date and year-to-date), formatted for Slack and printed for an external messenger or posted straight to Slack with `--post-slack` *(commission, month-to-date and year-to-date new in this release)*
- **Settlement status gating** — per-market `listMarketBook` status recorded on every run; partially settled outrights are held out of the report until Betfair closes the market *(new in 0.8.0)*
- **Per-market commission tracking** — `listClearedOrders` grouped by market read on every run and backfillable with `backfill-commission`; commission is charged per market, not per bet, so this is the only source for the net figures in the report *(new in this release)*
- **Non-interactive cert authentication** — `betfairlightweight` cert-based login for headless use *(new in 0.5.0)*
- **CLI entry point** — `python -m betfair_results_downloader` with `auth-test` subcommand *(new in 0.5.0)*
- **Chunked date-range download** — automatic splitting into safe Betfair settledDateRange windows *(new in 0.5.0)*
- **Scheduled automatic daily downloads** — gap detection, multi-window retry, macOS launchd installer

---

## Quick Start

```bash
git clone https://github.com/<your-org>/betfair-results-downloader.git
cd betfair-results-downloader
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\Activate.ps1
pip install -e .
```

`pip install -e .` takes the newest release of each dependency. To install the exact versions the scheduled job is run with instead, use the lock. The lock describes one environment, the one the scheduled job runs in: it was resolved on Python 3.14 on macOS and is checked in CI on Python 3.14 on Linux. It needs Python 3.12 or newer (its numpy pin does not support older versions) and has not been resolved or checked on Windows. Anywhere else, use `pip install -e .` above.

```bash
pip install --no-deps -r requirements.lock.txt
pip install --no-deps -e .
pip check
```

`--no-deps` stops pip resolving anything the lock does not name, and `pip check` reports a package the lock is missing.

Then:

1. Create your credentials file (see [Credentials file](#credentials-file)) — copy `secrets/credentials.template.json` as a starting point.
2. Enroll a Betfair client certificate (see [Betfair Certificate Enrollment](#betfair-certificate-enrollment)) and verify with `betfair-results auth-test`.
3. Run a one-off download: `betfair-results run` — download → enrich → CSV → market status → commission → racecard → results feed → Azure (if enabled).
4. *(Optional)* Install the daily scheduled job: `betfair-results schedule install`.

### Lookback (auto)

Scheduled runs compute their own incremental window via gap detection (see [Gap Detection](#gap-detection-logic)). For manual catch-up over an explicit range use `betfair-results backfill --from YYYY-MM-DD --to YYYY-MM-DD`.

### Run logs

Every run (scheduled or backfill) appends a structured record to
`outputs/run_history.jsonl` (or `schedule.log_dir` when set) — including
failed runs, so the history is a complete operational record. Scheduled runs
also emit human-readable log lines to stdout, captured by the platform
scheduler (e.g. `outputs/launchd.out.log` / `launchd.err.log` on macOS).
Inspect recent activity with `betfair-results schedule logs --tail 50`.

---

## Detailed Setup Guide

### Prerequisites

- **Python 3.10+**
- **A Betfair account** with the Exchange API activated and an **app key** registered ([Betfair Developer Program](https://developer.betfair.com/))
- *(Optional)* **Azure SQL database** if you want to publish market-level results
- *(Optional, for Azure)* **ODBC Driver 18 for SQL Server** installed on the machine running the publish step
- *(Optional, for scheduled mode)* **Two-factor authentication enabled** on your Betfair account — required to enroll the client certificate used by non-interactive login

### Install

```bash
git clone https://github.com/<your-org>/betfair-results-downloader.git
cd betfair-results-downloader
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Editable install (`-e`) is recommended so you can pull updates without reinstalling.

### Credentials file

The app reads credentials from `secrets/credentials.json` by default. You can store the real file anywhere (recommended: a local, non-cloud-synced directory such as `~/.betfair/`, mode 600 — cloud sync clients can evict the file to an online-only placeholder, which breaks non-interactive login, and their version history retains old copies of your secrets) and point at it via a tiny pointer file.

**To store `credentials.json` outside the repo:**

Create `secrets/credentials.location.json` (git-ignored by default) with:

```json
{"path": "/absolute/path/to/your/credentials.json"}
```

The resolver handles `~` expansion and relative paths. See [`secrets.py`](src/betfair_results_downloader/secrets.py) for the full resolution rules.

**Minimum fields:**

```json
{
  "betfair": {
    "username": "your-betfair-username",
    "password": "your-betfair-password",
    "app_key": "your-betfair-app-key"
  },
  "user": {
    "user_id": "YourName",
    "enable_azure_sql": false,
    "dry_run": true
  },
  "paths": {
    "results_csv_dir": "/absolute/path/to/output/folder"
  }
}
```

See [Configuration Reference](#configuration-reference) for the full schema including Azure SQL and the new `betfair.certs_dir` field for cert login.

---

### Betfair Certificate Enrollment

Cert-based login lets the app authenticate to Betfair **without any interactive step** — no browser, no prompts, no session timeouts mid-run. This is required for automated/scheduled use and is the approach Betfair officially supports for bot accounts. All download paths (`run`, `backfill`, scheduled mode) use cert-based auth.

#### What a client certificate is (and why Betfair needs one)

A client certificate is a cryptographic identity card. You generate a matching **public certificate** (`.crt`) and **private key** (`.key`) locally. You upload the `.crt` to your Betfair account — Betfair stores it and trusts any request signed by the matching private key. The `.key` file stays on your machine and must never leave it.

Betfair's documented non-interactive login endpoint (`identitysso-cert.betfair.com/api/certlogin`) requires a mutually-authenticated TLS handshake using this cert pair. The `betfairlightweight` library handles the TLS plumbing automatically once you tell it where your cert directory lives.

> **⚠️ Never share, commit, or upload your `.key` file.** Treat it like a password. Anyone with the `.key` can authenticate as you. If you ever suspect it has leaked, generate a new pair and replace the enrolled cert on your Betfair account immediately.

#### Prerequisites

- Betfair Exchange account with API access
- A registered **app key** (found in your Betfair Developer account)
- **Two-factor authentication enabled** on your Betfair account — Betfair will not accept a certificate upload without it

#### Step 1 — Generate the cert pair

Pick a safe location. Prefer a **local, non-cloud-synced** directory such as `~/.betfair/certs` — cloud sync clients (OneDrive, iCloud) can evict files to online-only placeholders, which breaks non-interactive login until the file is re-downloaded. If you run scheduled downloads on more than one machine, generate or copy the pair to the same local path on each.

```bash
CERTS_DIR="$HOME/.betfair/certs"
mkdir -p "$CERTS_DIR"

openssl req -x509 -newkey rsa:2048 \
  -keyout "$CERTS_DIR/client-2048.key" \
  -out    "$CERTS_DIR/client-2048.crt" \
  -days 3650 -nodes -subj "/CN=betfair"
```

**Flag-by-flag:**

| Flag | Meaning |
|---|---|
| `req -x509` | Create a self-signed X.509 certificate (Betfair doesn't need a CA signature) |
| `-newkey rsa:2048` | Generate a new 2048-bit RSA key pair |
| `-keyout` | Output path for the private key |
| `-out` | Output path for the public cert |
| `-days 3650` | Valid for 10 years — long enough that you won't have to rotate mid-project |
| `-nodes` | "No DES" — do not encrypt the private key with a passphrase (required, since headless runs can't prompt) |
| `-subj "/CN=betfair"` | Non-interactive subject line; skips the prompt tour |

**File naming matters.** `betfairlightweight` looks for files named exactly **`client-2048.crt`** and **`client-2048.key`** in the directory you point at. Don't rename them.

Verify the files and permissions:

```bash
ls -l "$CERTS_DIR"
# -rw-r--r--  client-2048.crt
# -rw-------  client-2048.key   <-- note mode 600, readable only by you
```

#### Step 2 — Upload the `.crt` to Betfair

1. Log in to [betfair.com](https://www.betfair.com) in a browser
2. Navigate to **My Account → My Security → Automated Login**
3. You'll be prompted to re-authenticate via 2FA
4. Click **Upload Certificate** and select **only** `client-2048.crt` (never upload the `.key`)
5. Betfair will display the SHA-256 fingerprint of the uploaded cert — you can cross-check it locally with:

   ```bash
   openssl x509 -in "$CERTS_DIR/client-2048.crt" -noout -fingerprint -sha256
   ```

6. Confirm the fingerprints match, then save

Enrollment is immediate — there is no waiting period.

#### Step 3 — Tell the app where the certs live

Add the `certs_dir` field to the `betfair` section of your `credentials.json`:

```json
{
  "betfair": {
    "username": "...",
    "password": "...",
    "app_key": "...",
    "certs_dir": "~/.betfair/certs"
  }
}
```

The directory must contain both `client-2048.crt` and `client-2048.key`. Tilde expansion (`~/...`) is supported.

#### Step 4 — Verify with `auth-test`

```bash
python -m betfair_results_downloader auth-test
```

Expected output on success:

```
Betfair auth-test (cert-based non-interactive login)
------------------------------------------------------------
Credentials source : /path/to/credentials.json
  username         : jo… (8 characters)
  app_key          : Ab… (16 characters)
  certs_dir        : /path/to/secrets/certs
  client-2048.crt  : OK
  client-2048.key  : OK

Attempting login()...
OK: session_token obtained (length=44)
OK: logout() clean
```

Exit code `0` means everything works. Any non-zero exit prints an actionable error.

#### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `betfair.certs_dir does not exist or is not a directory` | Path typo or wrong machine | Check the path resolves with `ls "$certs_dir"` |
| `Cert pair incomplete in <dir>. Missing: client-2048.key` | Key file got renamed, deleted, or never generated | Re-run the `openssl` command, or confirm the filename is exactly `client-2048.key` |
| `APIError: INVALID_USERNAME_OR_PASSWORD` | Wrong Betfair credentials, OR cert not yet enrolled on the account | Double-check username/password; re-verify the `.crt` upload in Betfair account settings |
| `APIError: CERT_AUTH_REQUIRED` | Account has cert login required but `auth-test` received only username/password | Confirm `certs_dir` is set in `credentials.json` and points at the directory containing both files |
| `FileNotFoundError: /certs` | `certs_dir` is unset and the library is falling back to its `/certs` default | Add `certs_dir` to the `betfair` block in `credentials.json` |
| 2FA prompt during upload step | Expected | Complete the 2FA challenge — Betfair requires it for every cert upload |

---

### Azure SQL Publishing

Azure publishing is **opt-in and safe by default**. It requires multiple explicit actions before any database writes can occur.

#### Safety gates

All four gates must be open before any row is written to `dbo.MarketResults` (see [Azure Publish Safety Gates — Scheduled Mode](#azure-publish-safety-gates-scheduled-mode)):

1. `user.enable_azure_sql: true` in credentials
2. `user.dry_run: false` in credentials
3. `schedule.publish_to_azure: true`
4. `schedule.allow_azure_publish: true`

If any gate is closed, the run completes as a dry run with no database writes.

#### Scope restriction

Azure publishing is restricted in code to:

- **Horse Racing** (`eventTypeId = 7`)
- **Greyhound Racing** (`eventTypeId = 4339`)

Other sports are downloaded and written to CSV but excluded from Azure uploads.

#### Incremental sync model

- Sync key: `(UserID, MarketID)`
- Inserts new rows; updates changed rows; **never deletes**
- DB-only rows (present in Azure but not in the current dataset) are left untouched
- A filtered unique index is enforced per user to prevent duplicates

#### Azure recovery tools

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

---

## CLI Reference

As of **0.5.0**, the package exposes a CLI entry point:

```bash
python -m betfair_results_downloader <command> [options]
```

Or, after `pip install -e .`, the console script:

```bash
betfair-results <command> [options]
```

### `auth-test`

**Status:** ✅ Implemented

Verifies that cert-based non-interactive Betfair login works with your current `credentials.json`. Loads credentials via the standard resolver, attempts `client.login()` using the cert pair at `betfair.certs_dir`, and reports the outcome with all secrets masked.

```bash
python -m betfair_results_downloader auth-test
```

Exit codes: `0` success · `1` auth/runtime failure · `2` config/file-missing failure.

See [Betfair Certificate Enrollment — Step 4](#step-4--verify-with-auth-test) for example output and troubleshooting.

### `run`

**Status:** ✅ Implemented

Runs one scheduled incremental download.

```bash
python -m betfair_results_downloader run
```

**What it does:**

1. Validates credentials up front (including the `schedule` section) and exits with the collected errors on bad configuration.
2. Computes the incremental download window via gap detection (see [Gap Detection](#gap-detection-logic)).
3. Uses the latest confirmed settled timestamp as the primary checkpoint, with canonical CSV fallback and a configurable safety overlap.
4. Downloads cleared orders using cert-based auth (chunked by `schedule.chunk_days`; chunk windows are half-open and contiguous so no instant falls between chunks).
5. Enriches with market catalogue (uses cache, timeout retry; enrichment failure is non-fatal — CSVs are still written).
6. Writes canonical + gzip snapshot CSVs, archives rows older than `user.canonical_archive_months`, and prunes snapshots beyond `user.snapshot_retention_days`.
7. Checks per-market settlement status via `listMarketBook` and updates `<results_csv_dir>/.cache/market_settlement_status.csv` — this is what lets `dm-report` hold back partially settled outrights (see [Enrichment cache](#enrichment-cache-results_csv_dircache) and `docs/openclaw-dm-reporting.md`). Non-fatal: a failure is announced as a warning and the run continues, with the report treating that window's markets as fully settled until the next run re-checks them.
8. Reads per-market commission via `listClearedOrders` (grouped by market) for the run's window, plus a re-query of every market ever seen pending whose figure is not yet final, and updates `<results_csv_dir>/.cache/market_commission.csv` — this is what lets `dm-report` show commission and net alongside gross (see [Enrichment cache](#enrichment-cache-results_csv_dircache) and `docs/openclaw-dm-reporting.md`). Non-fatal: a failure is announced as a warning and the run continues, with the report showing that window's markets as commission unknown until a later run re-reads them (recent markets missing from the store are re-read by id on every run).
9. Captures the forward racecard (see [`racecard`](#racecard)) so racing markets settling before the next run keep their full names. Non-fatal: a failure is announced as a warning.
10. Rebuilds the results feed (`market_results.csv` and its meta, see [Outputs](#outputs)) from the files the steps above left on disk. Non-fatal: on failure, or when this run's settlement-status check failed, the previous feed is kept and the run carries a warning.
11. Optionally publishes to Azure SQL (see [Azure Publish Safety Gates — Scheduled Mode](#azure-publish-safety-gates-scheduled-mode)). A failed publish records the run as `partial`, never as published.
12. On success: upserts `dbo.ScheduleState` with both UTC and scheduler-local coverage dates plus the latest confirmed settled timestamp (monotonic — an empty download keeps the previous checkpoint), writes audit markers, appends to `run_history.jsonl`. Failed runs are also recorded in `run_history.jsonl`.

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

Output: structured log lines to stdout (human-readable, one-per-event format).

### `retry`

**Status:** ✅ Implemented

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
- **Alerts:** each failed attempt posts one short alert saying which failure in a row it is and whether another retry follows; a success after failures posts one "recovered" message. Most hours the command exits at once without logging in to Betfair and posts nothing.

Exit codes: `0` = nothing to do, or success · `1` = failure · `2` = bad configuration (not posted to Slack: the scheduled run announces that).

### `backfill`

**Status:** ✅ Implemented

Downloads an explicit date range. No skip-marker check; does not advance scheduler coverage state fields.

```bash
python -m betfair_results_downloader backfill --from YYYY-MM-DD --to YYYY-MM-DD
```

Both `--from` and `--to` are required and inclusive (the final day is covered
through to midnight). The dates are UTC days. Azure publish gates apply.

Exit codes: `0` = success · `1` = failure, or a partial result such as CSV written but Azure publish failed · `2` = bad arguments or configuration.

### `backfill-commission`

**Status:** ✅ Implemented

One-off read of per-market commission for an explicit settled-date range. Reads `listClearedOrders` grouped by market for `[--from, --to]` and upserts the results into `<results_csv_dir>/.cache/market_commission.csv`. Downloads no bets, rewrites nothing else, and does not touch Azure.

```bash
python -m betfair_results_downloader backfill-commission --from YYYY-MM-DD --to YYYY-MM-DD
```

Both `--from` and `--to` are required and inclusive. Grouped rows are available for about a year back, so a fresh install can backfill the whole canonical — see [Troubleshooting](#troubleshooting) for the recommended one-off command after upgrading.

Exit codes: `0` = success · `1` = failure · `2` = bad arguments or configuration.

### `racecard`

**Status:** ✅ Implemented

Captures the full website name of every racing market starting in the next 30 hours ("Horse Racing / Morphettville (AUS) 14th Nov : R7 1200m Hcp") into `<results_csv_dir>/.cache/racecard.csv`. Betfair stops naming a racing market once it settles (in a live check `listMarketCatalogue` returned no settled racing market, even 2–6 hours after settlement), and `itemDescription` only gives "18:01 Morphettville" / "Win". So the names have to be taken before the race. Every `run` captures too. This command backs an hourly job that keeps names complete between the four daily runs:

```bash
python -m betfair_results_downloader racecard
python -m betfair_results_downloader schedule install-racecard   # hourly at :30
```

A failure exits `1` and prints the reason. It does not post to Slack: each run captures as well and announces its own failure.

### `backup`

**Status:** ✅ Implemented

Backs the working set up to every `paths.backup_dir` / `paths.backup_dirs` target now, or with `--verify` reads each target back and checks it. Every run backs up already; the command is for the first backup to a new target and for an occasional restore check. It makes no Betfair calls.

```bash
python -m betfair_results_downloader backup            # back up now
python -m betfair_results_downloader backup --verify   # check what the targets hold
```

`--verify` fails a target whose last backup left something undelivered, and requires every file in the target's manifest to be present with the recorded size and SHA-256 and to decompress to the end, and prints the manifest's timestamp, which is when a backup last reached that folder. An order snapshot or archive the manifest does not list (one put there before manifests existed) is printed as a `note:` when it decompresses to the end, and does not fail the check; a state bundle the manifest does not list still does. It reads every backed-up byte, so on a cloud folder it downloads them. Run it while no backup is writing: it takes no lock, and a file replaced part-way through reads as a mismatch.

Exit codes: `0` = success · `1` = a target is incomplete or failed its check · `2` = bad configuration (including no target configured).

### `seed-venues`

**Status:** ✅ Implemented

Teaches the venue store (`<results_csv_dir>/.cache/venue_tracks.csv`) which track, and so which country, each racing venue name means, from a CSV of website-style market names such as a Betfair "Betting P&L" download. Every racecard capture adds to the store, so this is for a first install or to fill in venues raced before the store existed: without it a venue stays country `Unknown` in the feed until the racecard next shows it. It makes no Betfair calls, never removes anything, and is safe to repeat. The next run's feed uses the result.

```bash
python -m betfair_results_downloader seed-venues --from-names "BettingPandL.csv"
python -m betfair_results_downloader seed-venues --from-names names.csv --column Name
```

Only racing names with an event date and a plain track or one tagged with a known country count ("Horse Racing / Ascot (AUS) 14th Nov : R7 1200m Hcp"); other sports, pool-bet events and tracks already marked `Unknown` are ignored.

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

### `export-market-results`

**Status:** ✅ Implemented

Rebuilds the dashboard's results feed (`market_results.csv` and `market_results.meta.json`, see [Outputs](#outputs)) from the files on disk. It makes no Betfair calls. Every run already does this, so the command is for a rebuild after a manual repair or on first install. Because it downloads nothing, it leaves the meta's `lastDownloadUtc` where the last run put it (`null` if no run has stamped the feed yet, in which case the dashboard waits for one): the dashboard judges the feed's age by that, so a rebuild cannot make a stopped downloader look fresh.

```bash
python -m betfair_results_downloader export-market-results
```

Exit codes: `0` = success · `1` = failure · `2` = bad configuration.

### `audit`

**Status:** ✅ Implemented

Reports missing settled-date gaps in the canonical CSV so you know exactly
what to backfill.

```bash
python -m betfair_results_downloader audit [--window DAYS]
```

Scans `cleared_orders_cleaned.csv` in the resolved results directory over the
last `--window` days (default 90 — Betfair's maximum backfill) and prints the
UTC calendar days on which no bet settled, with a ready-to-run `backfill`
command for the first range. The scan starts at the start of the window, or at
the first row if the data begins inside it, and ends at yesterday.

A day with no bets looks the same as a day that was never downloaded, so the
list shows where to look; it is not proof of a gap.

Exit codes: `0` = report produced, gaps or not · `1` = nothing to audit (no
canonical CSV, or no readable settled date in it) · `2` = bad configuration.

### `dm-report`

**Status:** ✅ Implemented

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
`docs/openclaw-dm-reporting.md` for configuration.

Behavior:

- shows **Today** (from the current day `12:00 AM` Australia/Sydney time), then **Yesterday** (the full previous calendar day), then **Week to date** (from the most recent Sunday `12:00 AM`)
- on **Sundays only**, replaces Week to date with **Last week** (the previous full Sunday-to-Saturday week, since Week to date would only repeat Today) and adds **Month to date** (from the 1st of the current month) and **Year to date** (from 1 January), all Australia/Sydney time
- is written for Slack: bold title and section headings, a bold Total line, and the title and timestamp together on the first line so a push notification says which report it is
- covers **all sports** — Horses and Greyhounds are always shown (even at `$0.00`), followed by one line per other sport with a settlement in the window, ordered by absolute profit
- every line leads with **net**, then gross and commission in brackets — `commission` is what Betfair actually charged the market (read via `listClearedOrders` grouped by market, since commission is a whole-market charge with no per-bet figure to show); the percentage is commission divided by gross profit for that sport and period, shown as `n/a` when gross is zero or a loss, or when any market in that line is commission unknown
- holds markets that Betfair has only partially settled out of every total, and summarizes them in a final "Pending" section instead — see [Settlement status gating](docs/openclaw-dm-reporting.md#settlement-status-gating)
- when a window has markets with no trustworthy commission figure yet, adds a line saying how many and that they are counted as $0.00 — see [Commission](docs/openclaw-dm-reporting.md#commission)
- with `report.breakouts` set in `credentials.json`, adds a section per breakout after Pending: a named subset of bets (by event type, side and order type) with bets, winners, gross, estimated commission and net for Today, Yesterday, Week to date, Month to date and Year to date — see [Breakouts](docs/openclaw-dm-reporting.md#breakouts)
- prefers the exact canonical CSV `cleared_orders_cleaned.csv` when present
- with `--csv PATH`, looks for the settlement status file at `<directory of PATH>/.cache/market_settlement_status.csv` and the commission store at `<directory of PATH>/.cache/market_commission.csv`; either being unreadable is logged and treated as absent
- prints the exact report body intended for user-facing delivery

See `docs/openclaw-dm-reporting.md` for the design rationale, the recommended split between launchd downloader cadence and OpenClaw report cadence, and the expected semantics of the 6:00 am versus 7:35 pm report.

### `schedule`

**Status:** ✅ Implemented

Manages the platform scheduled job that runs `betfair-results run` automatically.

For this deployment, the recommended production model is:

- use the OS scheduler (for example macOS launchd) for downloader cadence
- use a launchd agent running `dm-report --post-slack` for user-facing DM report cadence (OpenClaw remains supported for agent-delivered reports)

The built-in `schedule` command remains available, but it is not the preferred production control plane for the current OpenClaw reporting setup.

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
```

`schedule status` also reports whether the racecard job (`com.betfair.results.racecard`) is installed and loaded.

**Optional install overrides:**

```bash
# Override the primary run time
python -m betfair_results_downloader schedule install --time 07:00

# Override retry windows (comma-separated)
python -m betfair_results_downloader schedule install --time 07:00 --retries 10:00,20:00
```

The Python interpreter used is `sys.executable` (the one running the command), so run from your activated venv to ensure the correct interpreter is embedded in the scheduled job.

Exit codes: `0` = success · `1` = failure.

---

## Quick Start — Scheduled Mode

**Prerequisites:** Phase 1.1 cert auth must be working (`auth-test` returns 0) and `paths.results_csv_dir` must be set in `credentials.json`.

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
   ```

### Scheduler timezone and coverage semantics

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

---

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

---

### Gap Detection Logic

The incremental window is computed in three steps:

1. **Azure `dbo.ScheduleState`** — reads `LastConfirmedSettledAtUtc` for this user from Azure SQL when available.
2. **Canonical CSV** — reads the maximum `settledDate` directly from `cleared_orders_cleaned.csv` in the resolved results directory.
3. **Cold-start fallback** — current scheduler time minus `max_backfill_days`.

In all cases the checkpoint is pulled back by `min_overlap_hours` for safety re-download, then capped at `max_backfill_days` before the current time. This overlap is intended to protect against late-arriving or boundary-timestamp records while remaining safe under CSV dedupe.

### Azure ScheduleState schema maintenance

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

### Azure Publish Safety Gates — Scheduled Mode

All four gates must be open for the scheduler to write to Azure SQL:

| Gate | Credential/Config key | Description |
|---|---|---|
| 1 | `user.enable_azure_sql = true` | Master Azure toggle |
| 2 | `user.dry_run = false` | Second safety gate |
| 3 | `schedule.publish_to_azure = true` | Scheduler-level toggle |
| 4 | `schedule.allow_azure_publish = true` | Explicit scheduler opt-in |

If any gate is closed, CSV outputs are written and state is advanced normally, but Azure publishing is skipped with a log message.

---

## Configuration Reference

Full annotated `credentials.json` schema. Fields marked **required** are mandatory for the feature they belong to; fields marked *(new in 0.5.0)* were added for cert login.

### `betfair` (required)

| Field | Type | Default | Required | Notes |
|---|---|---|---|---|
| `username` | string | — | ✅ | Betfair Exchange account username |
| `password` | string | — | ✅ | Betfair Exchange account password |
| `app_key` | string | — | ✅ | Registered Betfair app key |
| `certs_dir` | string | `""` | Only for `auth-test` / scheduled mode *(new in 0.5.0)* | Path (`~` is expanded) to a directory containing `client-2048.crt` and `client-2048.key` |

### `user` (required)

| Field | Type | Default | Required | Notes |
|---|---|---|---|---|
| `user_id` | string | `"YourUserName"` | ✅ | Display name used in logs |
| `db_user_id` | string | `""` | Only if publishing to Azure | UserID key for the `MarketResults` table. Publishing is refused without it; `user_id` is not used in its place |
| `enable_azure_sql` | bool | `false` | ✅ | Master toggle for Azure publishing |
| `dry_run` | bool | `true` | ✅ | Second safety gate — must be `false` to actually write to DB |
| `snapshot_retention_days` | integer | `14` | Optional | Number of dated snapshot files to keep; older snapshots are deleted after each run. Set to `0` to disable pruning |
| `compress_snapshots` | bool | `true` | Optional | Write dated snapshots as gzip (`.csv.gz`, ~18× smaller). The canonical CSV is always uncompressed |
| `canonical_archive_months` | integer | `12` | Optional | Rows settled longer ago than this move from the canonical CSV into yearly `cleared_orders_archive_YYYY.csv.gz` files after each run. Set to `0` to disable archival |

> **Note:** downloads always fetch *all* settled orders on the account; sport
> filtering happens only at Azure-publish time, which is fixed in code to
> Horse Racing (7) and Greyhound Racing (4339). The former
> `days` / `include_horses` / `include_greyhounds` fields were GUI-era
> settings with no remaining effect and have been removed (they are ignored
> if still present in an old credentials file).

### `paths` (required)

| Field | Type | Required | Notes |
|---|---|---|---|
| `results_csv_dir` | string | **Required** | Path to where canonical and snapshot CSVs are written (`~` is expanded). Use a **local, non-cloud-synced** directory such as `~/BetfairData` — cloud sync eviction corrupted reads of the canonical twice. When empty, the run fails loudly; the old OneDrive-guessing fallback was removed. |
| `backup_dir` | string | Optional | One-way disaster-recovery copy target (e.g. a cloud-synced folder). At the end of each successful run it receives the compressed snapshots, the yearly archives, a dated bundle of the stores and a manifest (see [Backups](#backups)). Backup failures warn (to Slack) but never fail the run. A run never reads anything back from it. |
| `backup_dirs` | list of strings | Optional | Further copy targets, each treated like `backup_dir`. Two folders synced by two different services are two independent copies; one failing does not stop the other. |
| `backup_extra_files` | list of strings | Optional | Files outside `results_csv_dir` to carry in the state bundle (a spreadsheet or master file another tool keeps, the run history). A listed file that is missing is reported as a ⚠️ warning; the rest is still backed up. |
| `backup_retention` | object | Optional | How many dated copies each target keeps: `{"daily": 7, "weekly": 8, "monthly": 12}` keeps the newest 7 dates, the last copy of each of the latest 8 weeks and of each of the latest 12 months. Unset keeps the newest `user.snapshot_retention_days` dates only, as before. An object with every tier at zero (or `{}`) never prunes. Yearly archives are never pruned. |

### `schedule` (optional — for scheduled automatic downloads)

The timezone, limits and flags in this block are read by every `run` and `backfill`, and are checked whether or not `schedule.enabled` is set. `primary_time` and `retry_times` are used only by `betfair-results schedule install`, which refuses a bad one; with `schedule.enabled` false a download only warns about them. `schedule.enabled` adds the check that the certificate files unattended logins need are in `betfair.certs_dir`.

| Field | Type | Default | Notes |
|---|---|---|---|
| `enabled` | bool | `false` | Set `true` once the certificate is in place, so a missing certificate file is reported before a run starts. It does not start or stop scheduled runs; `betfair-results schedule install` and `uninstall` do that |
| `timezone` | string | `"Australia/Sydney"` | IANA timezone for scheduler-local day semantics and time interpretation (e.g. `"America/New_York"`) |
| `primary_time` | string | `"06:00"` | Primary daily run time, `HH:MM` format (local time in `timezone`) |
| `retry_times` | string[] | `["09:00", "19:00", "23:00"]` | Additional daily windows if primary run was missed or failed |
| `publish_to_azure` | bool | `true` | Whether the scheduler should attempt Azure SQL publishing |
| `allow_azure_publish` | bool | `false` | Explicit second gate for scheduler Azure writes (see [Safety Gates](#azure-publish-safety-gates-scheduled-mode)) |
| `max_backfill_days` | int | `90` | Maximum days to back-fill in a single run; 1 to 365 |
| `chunk_days` | int | `30` | Betfair API window size in days; 1 to 90 |
| `min_overlap_hours` | int | `2` | Hours to rewind before the last confirmed settled timestamp for safety overlap |
| `log_dir` | string | `""` | Directory for `run_history.jsonl`, `last_success_local_*.marker`, and `last_success_utc_*.marker` files (defaults to `outputs/` when empty) |

### `azure_sql` (required only if `user.enable_azure_sql = true`)

| Field | Type | Default | Notes |
|---|---|---|---|
| `server` | string | — | Azure SQL server hostname |
| `database` | string | — | Database name |
| `username` | string | — | SQL auth username |
| `password` | string | — | SQL auth password |
| `driver` | string | `"ODBC Driver 18 for SQL Server"` | ODBC driver name as installed locally |
| `port` | integer | `1433` | Optional |

### Full example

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

The tracked template lives at [`secrets/credentials.template.json`](secrets/credentials.template.json) — copy it to `secrets/credentials.json` (or an external path referenced by `credentials.location.json`) and fill it in.

---

## Outputs

### Backups

The working set lives on local disk, and Betfair only answers for recent markets, so a lost disk loses history that cannot be downloaded again. With a backup target configured, each successful run ends by copying to every target:

- **Order snapshots and yearly archives** — the `cleared_orders_cleaned_YYYY-MM-DD.csv.gz` and `cleared_orders_archive_YYYY.csv.gz` files, unchanged.
- **A state bundle** — `pipeline_state_YYYY-MM-DD.tar.gz`: every store under `.cache/` (settlement status, commission, racecard, venue tracks, catalogue caches) and each `paths.backup_extra_files` file under `extra/`, numbered, with an `extra/INDEX.json` naming the path each came from. It is rebuilt and copied again on every run that backs up, so a sync client uploads it each time. The stores hold answers Betfair no longer gives for old markets, so the orders alone do not rebuild them.
- **A manifest** — `backup_manifest.json`: the time of the backup, anything that backup failed to deliver (`undelivered`), and the size and SHA-256 of every file the target holds, taken from the local source as each file is copied.

The manifest is the one file a run reads back from a target, and the one a cloud folder can refuse to give back: a sync client that has evicted it to a cloud-only placeholder (after a reboot, say) will not download it for a background process on macOS, and the read fails with "Resource deadlock avoided". Each run therefore keeps its own copy of the manifest it last wrote to each target, under `<results_csv_dir>/.backup_manifests/`, and carries on from that copy when the target's manifest cannot be read; the fallback is logged, not warned, because the backup is complete. The copy records the mtime of the manifest it was taken from, and a target's manifest can still be stat'ed when it cannot be read, so a copy of an earlier manifest (its write failed, or the run was killed between the two writes) is refused rather than trusted. Only when there is no copy either is the manifest left as it is and the run warns. `backup --verify` always checks the target's own manifest, never the copy.

Dated files are thinned by `paths.backup_retention`. A bundle recorded as short of members (a missing extra file, a store that could not be read) never takes a retention slot or replaces a whole one, and bundles are only thinned by a run that has just delivered a whole one. A bundle the manifest has no record of is left alone and reported by `backup --verify`; delete it by hand once you have decided it is not needed. The backup runs last, after the stores have been refreshed, and is best-effort: a target that is offline or full produces a ⚠️ warning in the run message and never fails the run. Nor can one hold the run up: a run gives each target two minutes, then leaves it behind with a ⚠️ warning that names it and carries on to the other targets and the rest of the run. A cloud-sync folder can block a plain directory listing for as long as the sync client or the operating system likes (waiting on a permission prompt, for instance), and the first run a scheduled job makes against a new cloud folder is the likely time for it. The `backup` command has no such limit, so a first backup to a slow target can take as long as it needs. A run that downloads no rows writes no snapshot and does not back up; the stores it refreshed are in the next run's bundle.

**What it cannot tell you.** A backup "succeeds" when the files reach the target folder. Whether a sync client then uploaded them is invisible from here: a client that is signed out or not running leaves a healthy-looking local folder and nothing off the machine. Check the cloud side from time to time (the manifest's `writtenUtc` there should be from today), and run `backup --verify` occasionally.

**Restoring.** Copy the newest snapshot into `results_csv_dir` and decompress it to `cleared_orders_cleaned.csv`, copy the yearly archives beside it, and unpack the newest bundle there (`tar -xzf pipeline_state_YYYY-MM-DD.tar.gz`): the stores land in `.cache/` and the extra files in `extra/`, to be put back at the paths `extra/INDEX.json` lists. Then run `export-market-results` to rebuild the feed.

**Never put credentials in a backup target.** Nothing here copies `credentials.json` or certificates, and `backup_extra_files` should not list them: keep those in a password manager.

### CSV outputs (`paths.results_csv_dir`)

`results_csv_dir` should be **local disk** (default layout: `~/BetfairData`). If `paths.backup_dir` or `paths.backup_dirs` is set, each run ends with a one-way disaster-recovery backup to every target; see [Backups](#backups).

- **Canonical CSV** — `cleared_orders_cleaned.csv`. Stable filename, always reflects the rolling dataset (last `user.canonical_archive_months` months, default 12). Idempotent updates via `betId` dedupe.
- **Snapshot CSVs** — `cleared_orders_cleaned_YYYY-MM-DD.csv.gz`. Dated gzip copies of the canonical for short-term rollback; only the newest `user.snapshot_retention_days` (default 14) are kept, older ones are deleted after each run.
- **Yearly archives** — `cleared_orders_archive_YYYY.csv.gz`. Rows settled more than `user.canonical_archive_months` ago are moved here from the canonical, deduplicated on `betId`. Read them with `pandas.read_csv` directly (gzip is transparent).

- **Results feed** — `market_results.csv` and `market_results.meta.json`, rebuilt at the end of every run. One row per finished market: `marketId`, `eventTypeId`, `sport`, `market` (the website-style name), `nameSource` (`racecard`, `catalogue`, `item_description` or `fallback`), `settledUtc`, `settledLocal` (Sydney), `betCount`, `grossProfit`, `commission`, `netProfit`. This is what the Betfair dashboard ingests in place of the website "Betting P&L" download. The feed is cumulative: when a market's bets move from the rolling canonical into the yearly archives, its last row is carried forward from the previous feed. Each write first copies the current consistent pair to `market_results.prev.csv` / `.prev.meta.json`, so a run that dies between the two replacements heals on the next run. A market appears only once its figure is final, decided by the same code as `dm-report`:
  - A partially settled outright is held back until Betfair closes it. It then appears once, for the whole market, at its close: the time of its last settled leg when no run saw the market still open after that leg (a race or a match market a run caught mid-settlement keeps its real time), otherwise the moment a run observed the close. The status file records when each market was last seen open (`lastPendingUtc`) for this. `dm-report` keeps the observed close throughout, so the two can place such a market up to ten hours apart.
  - A market whose commission is not yet known is held back until a later run reads it. A zero commission on a small win is judged by the same three-band rule as `dm-report` (genuine up to 10 cents; from 10 to 15 cents once read a day after settlement; never above).

  Gross and bet count are Betfair's whole-market figures from the commission store, which matched the website download to the cent. A racing market the racecard missed is named from `itemDescription`, using the track the venue store has recorded for that venue (see `venue_tracks.csv` below). A horse racing venue that has meant both an Australian and a UK or Irish track (Ascot, York) is told apart by its start time: Australian before 11:00 UTC, UK or Irish from 11:30 to 21:30 UTC. The country is `Unknown` when the venue has never been seen, when it is shared in any other way, when `itemDescription` gives no start time, or when the start falls outside those hours. A run warns if recent markets given a country this way were charged commission at the other country's rate. Irish horse racing meetings are tagged `(IRE)`, as in `Horse Racing / Thurles (IRE) 3rd Dec : 2m Hrd`. The website shows British and Irish meetings alike without brackets, and the dashboard counts a track without brackets as UK. The tag goes on every horse racing name whose plain track is one of the 26 Irish racecourses listed in `irish_courses.py`, whichever source named the market, including rows carried from an earlier feed. The racecard's country code audits that list: a run warns when the racecard shows an Irish horse racing meeting the list would miss, places a listed course in another country, or shows an Irish meeting in another sport (the tag covers horse racing only). The meta counts tagged markets as `irishMarkets`. The meta records `generatedUtc` (when the feed was built), `lastDownloadUtc` (when a run last downloaded from Betfair; `null` until one has), `dataThroughUtc`, a `csvSha256` of the CSV, `schemaVersion`, and counts of held-back markets and name sources. A run warns when a market has waited more than 48 hours for its commission.

### Enrichment cache (`<results_csv_dir>/.cache/`)

- `market_catalogue_event_cache.csv` — accumulating cache of market catalogue lookups
- `market_catalogue_event_latest.csv` — latest snapshot
- `market_settlement_status.csv` — per-market settlement status observed via `listMarketBook`, columns `marketId`, `status`, `activeRunners`, `source` (`book` or `absent`), `checkedUtc`, `firstPendingUtc`, `closedObservedUtc`; used by `dm-report` to hold back partially settled markets (see `docs/openclaw-dm-reporting.md`)
- `market_commission.csv` — per-market commission observed via `listClearedOrders` grouped by market, columns `marketId`, `eventTypeId`, `settledDateUtc`, `betCount`, `grossProfit`, `commission`, `fetchedUtc`; used by `dm-report` to show commission and net alongside gross (see `docs/openclaw-dm-reporting.md`)

- `racecard.csv` — forward racing card captured by `racecard` and every run, columns `marketId`, `eventTypeId`, `eventId`, `eventName`, `venue`, `countryCode`, `marketName`, `marketStartTime`, `capturedUtc`. Rows for markets never bet on are dropped 72 hours after their start.
- `venue_tracks.csv` — every venue-to-track pairing a racecard capture or `seed-venues` has recorded, columns `eventTypeId`, `venue`, `track` (`Ascot (AUS)`, or plain `Ascot` for a UK or Irish meeting; the feed's `(IRE)` tag is never stored here), `source` (`racecard` or `names`), `firstSeenUtc`. Rows are only ever added. The feed reads it to give a fallback racing name its country after the racecard has dropped the venue's markets. It is data rather than code so that the tracks an account bets on stay out of the repository. If it is unreadable the feed says so and falls back to the current racecard

All five are git-ignored.

**Note on enrichment:** Betfair commonly returns zero market catalogues for already-settled markets. The app will report `"API returned 0 catalogues (common for settled markets). Enriched from cache only."` This is expected behaviour, not an error.

### Publishing outputs

The canonical CSV is the source of truth. The optional Azure SQL channel consumes it independently:

- **Azure SQL** (`dbo.MarketResults`) — aggregated market-level results for horse racing and greyhound racing only. Incremental sync via `(UserID, MarketID)` key. Gated by four safety switches.

---

## Scheduled Automatic Downloads — rollout history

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

Full design document (architecture, config schema, safety gates, state model, error handling, open questions) is captured in the project's planning conversation. Summary:

- **Source of truth for the incremental checkpoint:** `dbo.ScheduleState.LastConfirmedSettledAtUtc` + canonical CSV fallback
- **Retry pattern:** primary run at user-configured time (default `06:00`) with additional windows at `09:00`, `19:00`, `23:00`; every window performs a real incremental download from the timestamp checkpoint (day-level skip suppression was retired with the intraday checkpoint redesign)
- **Safety:** four-gate Azure publish model (`enable_azure_sql` + `dry_run=false` + `schedule.publish_to_azure` + `schedule.allow_azure_publish`)
- **Auth:** cert-based only — shipped in Phase 1.1, verified via `auth-test`
- **Concurrency:** one scheduler machine owns the working set. (The old two-machine claim rested on both machines rewriting the same OneDrive canonical with `betId` dedupe; since the working set moved to local disk, a second machine would hold a divergent canonical. If a second machine must run, give it its own `results_csv_dir` **and its own `backup_dir`** — the backup copier assumes a single writer per backup directory.)
- **Backfill:** `python -m betfair_results_downloader backfill --from YYYY-MM-DD --to YYYY-MM-DD` for manual catch-up

---

## Repository Structure

```
src/betfair_results_downloader/
  __main__.py             # CLI entry point (auth-test, run, backfill, backfill-commission, audit, schedule, dm-report)
  downloader_core.py      # Betfair cleared-orders download, catalogue enrichment, CSV outputs, Azure prep
  market_status.py        # Per-market settlement status (partial vs fully settled) via listMarketBook
  commission.py           # Per-market commission (gross, commission, net) via listClearedOrders grouped by market
  betfair_net.py          # Transient-failure retry policy and request batching for Betfair calls
  csv_utils.py            # Canonical CSV dedupe, numeric market/bet keys, atomic write
  azure_publish.py        # Azure SQL incremental sync plan + apply
  azure_common.py         # Shared Azure ODBC connection-string builder
  slack_notify.py         # Slack delivery with retry (dm-report --post-slack, run failure alerts)
  backup.py               # One-way backup (snapshots, state bundle, manifest) and its verify
  audit.py                # Settled-date gap analysis (backs the `audit` command)
  secrets.py              # Credentials resolver + validator
  config.py               # ScheduleConfig dataclass + event type constants
  paths.py                # Results/backup dir resolution (fail-loud, no guessing)
  scheduler/              # Scheduled-downloads package
    auth.py               # build_api_client() — cert-based login
    date_windows.py       # chunk_date_range() — safe API windowing
    gap_detector.py       # compute_backfill_window() — Azure/CSV/cold-start
    runner.py             # run_scheduled() / run_backfill() — headless pipeline
    state.py              # ScheduleState read/upsert, JSONL history, markers
    time_semantics.py     # Scheduler-local vs UTC "today" resolution
    installers/           # Platform-specific scheduler installers
      launchd.py          # macOS LaunchAgent plist
  reporting/              # dm-report generation
    daily_dm_report.py    # Windows, per-sport breakdown, settlement gating, commission/net, text rendering
    schema.py             # Cleared-orders normalisation + Betfair event-type → sport labels
    io.py                 # Results CSV discovery and loading

tests/                    # Pytest suite (see CONTRIBUTING.md)
docs/
  openclaw-dm-reporting.md          # dm-report design, windows, settlement gating, delivery
scripts/                  # ScheduleState DDL scripts + dm-report shell wrapper
secrets/
  credentials.template.json   # committed seed template
  credentials.json            # git-ignored; copy from the template
  credentials.location.json   # git-ignored; optional pointer to an external credentials file
outputs/                  # Scheduler artifacts: run_history.jsonl, success markers, launchd logs (git-ignored)
```

Data files (canonical CSV, snapshots, archives, and the `.cache/` enrichment and
settlement-status files) live under `paths.results_csv_dir`, not in the repo.

---

## Troubleshooting

### Downloads

- **"… did not start: the pipeline lock … is held by pid N (command, started …)"** — another downloader command is writing the same results directory. `run`, `backfill`, `backfill-commission` and `export-market-results` take one lock between them (`<results_csv_dir>/.pipeline.lock`) so they cannot overwrite each other's files. Wait for the named command to finish and run yours again. `run` waits up to ten minutes before failing this way, whether launchd or a person started it, and the next scheduled run then covers the same window. The lock is released when its process exits, however it exits, so there is never a stale lock to delete.
- **A Slack alert ends "(truncated; full text in the log)" or names only an error code** — alerts carry a short form of each error (the Betfair call and its error code). The request parameters and the full response are in `outputs/launchd.err.log` (or `outputs/retry.err.log` for a retry), on the line after the warning: "Full error for the warning above".
- **"Failure N of 6 in a row; it will be retried on the hour"** — the run did not deliver and the hourly `retry` job will try again. After the sixth the alert says retries have stopped; the next scheduled run is then the next attempt, and one success re-arms them. If the alert says the retry job is not installed, run `schedule install-retry`.
- **Credentials not found** — check that `secrets/credentials.json` (or the path in `credentials.location.json`) exists and contains valid JSON.
- **"API returned 0 catalogues"** — expected for already-settled markets; enrichment falls back to the cache.
- **Azure publish silently skipped** — verify all four safety gates are open (see [Azure SQL Publishing](#azure-sql-publishing)).
- **"Azure publish failed: … the ODBC driver could not load OpenSSL 3"** (macOS) — Microsoft's ODBC Driver 18 loads OpenSSL from Homebrew's unversioned `opt/openssl` directory and supports OpenSSL 1.0, 1.1 and 3.0 only. When a `brew upgrade` makes `openssl` a newer version, every Azure connection fails with SQLSTATE 08001. `schedule install` and `schedule install-retry` guard against this by writing `DYLD_LIBRARY_PATH=<Homebrew>/opt/openssl@3/lib` into the job, and say so when they do; jobs installed before this guard existed need reinstalling once, and `schedule status` shows on its `odbc openssl` lines which installed jobs carry the setting, and says when a job's directory has lost OpenSSL 3 (`brew reinstall openssl@3`) or belongs to the other architecture's Homebrew (reinstall the job). Only the Homebrew that matches the Python's architecture is used. If the alert instead says OpenSSL 3 could not be loaded *from* a directory, the job is already guarded and OpenSSL 3 itself has gone: `brew reinstall openssl@3`. A command run by hand from a shell has no such setting: run `brew link --force openssl@3`, or prefix the command with `DYLD_LIBRARY_PATH="$(brew --prefix)/opt/openssl@3/lib"`. Nothing is lost while it fails, because the publish is a diff against the database and catches up on the next success.
- **"⚠️ Market settlement status check failed" on a run** — `listMarketBook` was unreachable; the run still succeeded and the next run re-checks. Until then `dm-report` counts that window's markets as final (its pre-gating behaviour).
- **"⚠️ Commission read failed" on a run** — `listClearedOrders` (grouped by market) was unreachable or raised; the run still succeeded, and later runs re-read the missed markets by id (every market settled in the last fortnight with no row in the store, up to 2,000 per run). Until then `dm-report` shows that window's markets as commission unknown rather than guessing a figure.
- **After upgrading, run `backfill-commission --from <a date up to a year ago> --to <today>` once** (or from the start of the canonical) — the commission store starts empty, so every historical section would otherwise read "Commission unknown" until each market's window happens to be re-read naturally.

### Reports

- **A market sits in "Pending" for weeks** — expected for outrights (tournament winners, season markets): Betfair settles losers early and the market only closes at the final. Inspect `<results_csv_dir>/.cache/market_settlement_status.csv`; `status` OPEN with `activeRunners > 0` confirms it. The run log's "Oldest pending market first seen N day(s) ago" line tracks it.
- **A sport line appears one day and not the next** — only sports with a settlement in the window get a line; Horses and Greyhounds are always shown.
- **"⚠️ N bet rows have an unreadable profit (counted as $0.00); oldest settled <date>"** — that many rows in the canonical have a profit that is blank or not a number, so every total that includes them is off by their real amount. The canonical is damaged at those rows; re-download their dates with `backfill` (rows are replaced by `betId`).
- **Yesterday differs between the 6:00 AM and 7:35 PM reports** — it should not; both cover the same closed day. A difference means a market closed in between and was counted on its close day, or a late download filled in yesterday's rows.
- **"Commission unknown for N markets" in a section** — those markets have no trustworthy row yet in `<results_csv_dir>/.cache/market_commission.csv`: either nothing has been read for them, or they were only read before they closed (a partially settled market reports commission `0.0` until it closes). They are counted as $0.00 commission until the next run re-reads them; run `backfill-commission` to fill the gap immediately instead of waiting.

### Cert authentication

See the [Cert Enrollment Troubleshooting table](#troubleshooting) above.

### Python environment

- **`pyodbc` import fails on macOS** — install the ODBC driver first: `brew install unixodbc` then `brew tap microsoft/mssql-release && brew install msodbcsql18`. Only required if using Azure publishing.
- **`ModuleNotFoundError: betfair_results_downloader`** — run `pip install -e .` from the repo root with your venv activated.

---

## Safety Notes

- Real credentials and outputs are **never committed**. `.gitignore` excludes `secrets/credentials.json`, `secrets/credentials.location.json`, `outputs/`, and all `*.csv` / `*.parquet` / `*.xlsx` files.
- Keep this behaviour intact when adding new files.
- **Never share, commit, or upload your `client-2048.key`** file. Treat it like a password.

---

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for developer setup, quality checks, and release steps.

---

## Disclaimer

This project is for **personal analytics and learning**. You are responsible for compliance with Betfair's terms of service and any applicable laws or regulations in your jurisdiction.
