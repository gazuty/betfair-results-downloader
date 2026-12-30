# Betfair Results Downloader

![CI](https://github.com/gazuty/betfair-results-downloader/actions/workflows/ci.yml/badge.svg)

Download your own Betfair Exchange betting history to plain CSV files on your Mac, keep it up to date automatically, and get a daily profit summary net of commission.

It runs unattended: scheduled launchd jobs log in with a client certificate, fetch what has settled since the last run, and tell you on Slack when something needs attention. Everything stays on your machine unless you switch on the optional Azure SQL publishing.

## What it does

- Downloads your account's settled bets from a headless CLI, with structured logs, idempotent re-runs and gap auditing
- Writes a canonical CSV plus compressed dated snapshots, with automatic retention and yearly archival
- Adds market metadata, per-market settlement status and per-market commission
- Logs in non-interactively with a Betfair client certificate
- Runs daily on a schedule on macOS (launchd), with gap detection and retries
- Reports net, gross and commission by sport, printed or posted to Slack
- Optionally publishes market-level results to Azure SQL behind multiple safety gates
- Backs up the working set and builds a results feed

See the [full feature list](docs/architecture.md#features).

## Requirements

- **Python 3.10+** (the pinned lock install below needs 3.12 or newer)
- **A Betfair account** with the Exchange API activated and an **app key** registered ([Betfair Developer Program](https://developer.betfair.com/))
- **Two-factor authentication** enabled on that account, to enrol the client certificate used to log in
- **macOS** for scheduled runs

See [Prerequisites](docs/setup.md#prerequisites) for the optional Azure requirements.

## Quick start

```bash
git clone https://github.com/gazuty/betfair-results-downloader.git
cd betfair-results-downloader
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Then:

1. **Credentials.** Copy `secrets/credentials.template.json` to `secrets/credentials.json` and fill in your Betfair username, password, app key, the folder that will hold your certificate (`betfair.certs_dir`) and a folder for the results (`paths.results_csv_dir`). See [Credentials file](docs/setup.md#credentials-file).
2. **Certificate.** Enrol a Betfair client certificate and check the login works with `betfair-results auth-test`. See [Betfair Certificate Enrollment](docs/setup.md#betfair-certificate-enrollment).
3. **First download.** `betfair-results run` downloads your settled bets and writes `cleared_orders_cleaned.csv` to the results folder. The first run reaches back up to `schedule.max_backfill_days` (90 by default).
4. **Keep it current** *(optional)*. `betfair-results schedule install` adds the daily launchd job. See [Scheduling](docs/scheduling.md).

Nothing is written to a database unless you open all four [safety gates](docs/azure.md#azure-publish-safety-gates--scheduled-mode); out of the box the tool only writes files under your results folder.

To install the exact dependency versions the scheduled job is tested with, see [Install](docs/setup.md#install).

## Commands

Run as `betfair-results <command>`. Full options and exit codes are in the [CLI reference](docs/cli.md).

| Command | Purpose |
|---|---|
| [`auth-test`](docs/cli.md#auth-test) | Verify that cert-based non-interactive Betfair login works |
| [`run`](docs/cli.md#run) | Run one scheduled incremental download |
| [`retry`](docs/cli.md#retry) | Run the scheduled download again when the last attempt did not deliver |
| [`backfill`](docs/cli.md#backfill) | Download an explicit date range |
| [`backfill-commission`](docs/cli.md#backfill-commission) | Read per-market commission for an explicit settled-date range |
| [`racecard`](docs/cli.md#racecard) | Capture the names of upcoming racing markets |
| [`backup`](docs/cli.md#backup) | Back up the working set now, or verify the backups |
| [`seed-venues`](docs/cli.md#seed-venues) | Teach the venue store which track each racing venue name means |
| [`export-market-results`](docs/cli.md#export-market-results) | Rebuild the results feed from the files on disk |
| [`audit`](docs/cli.md#audit) | Report missing settled-date gaps in the canonical CSV |
| [`dm-report`](docs/cli.md#dm-report) | Render the daily DM report, and optionally post it to Slack |
| [`schedule`](docs/cli.md#schedule) | Install, remove or inspect the scheduled jobs |

## Documentation

- [Detailed setup guide](docs/setup.md): prerequisites, install, credentials file and certificate enrolment
- [CLI reference](docs/cli.md): every command, its options and exit codes
- [Scheduling](docs/scheduling.md): scheduled mode, timezones, platform notes and gap detection
- [Configuration reference](docs/configuration.md): the `credentials.json` schema with a full example
- [Outputs](docs/outputs.md): backups, CSV files, enrichment cache, lookback and run logs
- [Azure SQL publishing](docs/azure.md): safety gates, sync model and schema maintenance
- [Troubleshooting](docs/troubleshooting.md): common warnings and errors
- [Architecture](docs/architecture.md): how a run works, features and repository layout
- [DM reporting](docs/dm-reporting.md): report design, windows and delivery
- [Security policy](SECURITY.md): how to report a vulnerability

## Safety Notes

- Real credentials and outputs are **never committed**. `.gitignore` excludes `secrets/credentials.json`, `secrets/credentials.location.json`, `outputs/`, and all `*.csv` / `*.parquet` / `*.xlsx` files.
- Keep this behaviour intact when adding new files.
- **Never share, commit, or upload your `client-2048.key`** file. Treat it like a password.

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for developer setup, quality checks, and release steps.

## Disclaimer

This project is for **personal analytics and learning**. You are responsible for compliance with Betfair's terms of service and any applicable laws or regulations in your jurisdiction.

## Licence

Released under the [MIT Licence](LICENSE).
