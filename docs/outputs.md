# Outputs

## Backups

The working set lives on local disk, and Betfair only answers for recent markets, so a lost disk loses history that cannot be downloaded again. With a backup target configured, each successful run ends by copying to every target:

- **Order snapshots and yearly archives** — the `cleared_orders_cleaned_YYYY-MM-DD.csv.gz` and `cleared_orders_archive_YYYY.csv.gz` files, unchanged.
- **A state bundle** — `pipeline_state_YYYY-MM-DD.tar.gz`: every store under `.cache/` (settlement status, commission, racecard, venue tracks, catalogue caches; hidden files, lock files and files moved aside as `.damaged` are left out) and each `paths.backup_extra_files` file under `extra/`, numbered, with an `extra/INDEX.json` naming the path each came from. It is rebuilt and copied again on every run that backs up, so a sync client uploads it each time. The stores hold answers Betfair no longer gives for old markets, so the orders alone do not rebuild them.
- **A manifest** — `backup_manifest.json`: the time of the backup, anything that backup failed to deliver (`undelivered`), and the size and SHA-256 of every file the target holds, taken from the local source as each file is copied.

The manifest is the one file a run reads back from a target, and the one a cloud folder can refuse to give back: a sync client that has evicted it to a cloud-only placeholder (after a reboot, say) will not download it for a background process on macOS, and the read fails with "Resource deadlock avoided". Each run therefore keeps its own copy of the manifest it last wrote to each target, under `<results_csv_dir>/.backup_manifests/`, and carries on from that copy when the target's manifest cannot be read; the fallback is logged, not warned, because the backup is complete. The copy records the mtime of the manifest it was taken from, and a target's manifest can still be stat'ed when it cannot be read, so a copy of an earlier manifest (its write failed, or the run was killed between the two writes) is refused rather than trusted. Only when there is no copy either is the manifest left as it is and the run warns. `backup --verify` always checks the target's own manifest, never the copy.

Dated files are thinned by `paths.backup_retention`. A bundle recorded as short of members (a missing extra file, a store that could not be read) never takes a retention slot or replaces a whole one, and bundles are only thinned by a run that has just delivered a whole one. A bundle the manifest has no record of is left alone and reported by `backup --verify`; delete it by hand once you have decided it is not needed. The backup runs last, after the stores have been refreshed, and is best-effort: a target that is offline or full produces a ⚠️ warning in the run message and never fails the run. Nor can one hold the run up: a run gives each target two minutes, then leaves it behind with a ⚠️ warning that names it and carries on to the other targets and the rest of the run. A cloud-sync folder can block a plain directory listing for as long as the sync client or the operating system likes (waiting on a permission prompt, for instance), and the first run a scheduled job makes against a new cloud folder is the likely time for it. The `backup` command has no such limit, so a first backup to a slow target can take as long as it needs. A run that downloads no rows writes no snapshot and does not back up; the stores it refreshed are in the next run's bundle.

**What it cannot tell you.** A backup "succeeds" when the files reach the target folder. Whether a sync client then uploaded them is invisible from here: a client that is signed out or not running leaves a healthy-looking local folder and nothing off the machine. Check the cloud side from time to time (the manifest's `writtenUtc` there should be from today), and run `backup --verify` occasionally.

**Restoring.** Copy the newest snapshot into `results_csv_dir` and decompress it to `cleared_orders_cleaned.csv`, copy the yearly archives beside it, and unpack the newest bundle there (`tar -xzf pipeline_state_YYYY-MM-DD.tar.gz`): the stores land in `.cache/` and the extra files in `extra/`, to be put back at the paths `extra/INDEX.json` lists. Then run `export-market-results` to rebuild the feed.

**Never put credentials in a backup target.** Nothing here copies `credentials.json` or certificates, and `backup_extra_files` should not list them: keep those in a password manager.

## CSV outputs (`paths.results_csv_dir`)

`results_csv_dir` should be **local disk** (default layout: `~/BetfairData`). If `paths.backup_dir` or `paths.backup_dirs` is set, each run ends with a one-way disaster-recovery backup to every target; see [Backups](#backups).

- **Canonical CSV** — `cleared_orders_cleaned.csv`. Stable filename, always reflects the rolling dataset (last `user.canonical_archive_months` months, default 12). Idempotent updates via `betId` dedupe.
- **Snapshot CSVs** — `cleared_orders_cleaned_YYYY-MM-DD.csv.gz`. Dated gzip copies of the canonical for short-term rollback; only the newest `user.snapshot_retention_days` (default 14) are kept, older ones are deleted after each run.
- **Yearly archives** — `cleared_orders_archive_YYYY.csv.gz`. Rows settled more than `user.canonical_archive_months` ago are moved here from the canonical, deduplicated on `betId`. Read them with `pandas.read_csv` directly (gzip is transparent).

- **Results feed** — `market_results.csv` and `market_results.meta.json`, rebuilt at the end of every run. One row per finished market: `marketId`, `eventTypeId`, `sport`, `market` (the website-style name), `nameSource` (`racecard`, `catalogue`, `item_description` or `fallback`), `settledUtc`, `settledLocal` (Sydney), `betCount`, `grossProfit`, `commission`, `netProfit`. It is read by a separate dashboard (not part of this repo) in place of the website "Betting P&L" download. The feed is cumulative: when a market's bets move from the rolling canonical into the yearly archives, its last row is carried forward from the previous feed. Each write first copies the current consistent pair to `market_results.prev.csv` / `.prev.meta.json`, so a run that dies between the two replacements heals on the next run. A market appears only once its figure is final, decided by the same code as `dm-report`:
  - A partially settled outright is held back until Betfair closes it. It then appears once, for the whole market, at its close: the time of its last settled leg when no run saw the market still open after that leg (a race or a match market a run caught mid-settlement keeps its real time), otherwise the moment a run observed the close. The status file records when each market was last seen open (`lastPendingUtc`) for this. `dm-report` keeps the observed close throughout, so the two can place such a market up to ten hours apart.
  - A market whose commission is not yet known is held back until a later run reads it. A zero commission on a small win is judged by the same three-band rule as `dm-report` (genuine up to 10 cents; from 10 to 15 cents once read a day after settlement; never above).

  Gross and bet count are Betfair's whole-market figures from the commission store, which matched the website download to the cent. A racing market the racecard missed is named from `itemDescription`, using the track the venue store has recorded for that venue (see `venue_tracks.csv` below). A horse racing venue that has meant both an Australian and a UK or Irish track (Ascot, York) is told apart by its start time: Australian before 11:00 UTC, UK or Irish from 11:30 to 21:30 UTC. The country is `Unknown` when the venue has never been seen, when it is shared in any other way, when `itemDescription` gives no start time, or when the start falls outside those hours. A run warns if recent markets given a country this way were charged commission at the other country's rate. Irish horse racing meetings are tagged `(IRE)`, as in `Horse Racing / Thurles (IRE) 3rd Dec : 2m Hrd`. The website shows British and Irish meetings alike without brackets, and the dashboard counts a track without brackets as UK. The tag goes on every horse racing name whose plain track is one of the 26 Irish racecourses listed in `irish_courses.py`, whichever source named the market, including rows carried from an earlier feed. The racecard's country code audits that list: a run warns when the racecard shows an Irish horse racing meeting the list would miss, or places a listed course in another country. An Irish meeting in another sport is only logged: the tag covers horse racing, and nothing can be corrected. The meta counts tagged markets as `irishMarkets`. The meta records `generatedUtc` (when the feed was built), `lastDownloadUtc` (when a run last downloaded from Betfair; `null` until one has), `dataThroughUtc`, a `csvSha256` of the CSV, `schemaVersion`, and counts of held-back markets and name sources. A run warns when a market has waited more than 48 hours for its commission, or has had no settlement status recorded 48 hours after its last bet settled.

## Enrichment cache (`<results_csv_dir>/.cache/`)

- `market_catalogue_event_cache.csv` — accumulating cache of market catalogue lookups
- `market_catalogue_event_latest.csv` — latest snapshot
- `market_settlement_status.csv` — per-market settlement status observed via `listMarketBook`, columns `marketId`, `status`, `activeRunners`, `source` (`book` or `absent`), `checkedUtc`, `firstPendingUtc`, `closedObservedUtc`, `lastPendingUtc`; used by `dm-report` to hold back partially settled markets (see `docs/dm-reporting.md`)
- `market_commission.csv` — per-market commission observed via `listClearedOrders` grouped by market, columns `marketId`, `eventTypeId`, `settledDateUtc`, `betCount`, `grossProfit`, `commission`, `fetchedUtc`; used by `dm-report` to show commission and net alongside gross (see `docs/dm-reporting.md`)

- `racecard.csv` — forward racing card captured by `racecard` and every run, columns `marketId`, `eventTypeId`, `eventId`, `eventName`, `venue`, `countryCode`, `marketName`, `marketStartTime`, `capturedUtc`. Rows for markets never bet on are dropped 72 hours after their start.
- `venue_tracks.csv` — every venue-to-track pairing a racecard capture or `seed-venues` has recorded, columns `eventTypeId`, `venue`, `track` (`Ascot (AUS)`, or plain `Ascot` for a UK or Irish meeting; the feed's `(IRE)` tag is never stored here), `source` (`racecard` or `names`), `firstSeenUtc`. Rows are only ever added. The feed reads it to give a fallback racing name its country after the racecard has dropped the venue's markets. It is data rather than code so that the tracks an account bets on stay out of the repository. If it is unreadable the feed says so and falls back to the current racecard

These files live in your results directory, not in the repo; `.gitignore` also excludes every `*.csv` except the invented test fixtures.

**Note on enrichment:** Betfair commonly returns zero market catalogues for already-settled markets. The log then says `Enriched metadata from cache only (API returned 0). Cache rows=N.` This is expected behaviour, not an error.

## Lookback (auto)

Scheduled runs compute their own incremental window via gap detection (see [Gap Detection](scheduling.md#gap-detection-logic)). For manual catch-up over an explicit range use `betfair-results backfill --from YYYY-MM-DD --to YYYY-MM-DD`.

## Run logs

Every run (scheduled or backfill) appends a structured record to
`outputs/run_history.jsonl` (or `schedule.log_dir` when set) — including
failed runs, so the history is a complete operational record. Scheduled runs
also emit human-readable log lines to stdout, captured by the platform
scheduler (e.g. `outputs/launchd.out.log` / `launchd.err.log` on macOS).
Inspect recent activity with `betfair-results schedule logs --tail 50`.
