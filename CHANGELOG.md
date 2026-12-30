# Changelog

## [Unreleased]

### Added

- **Irish meetings are their own country in the feed.** The website names British and Irish meetings alike, with no country in brackets, so the dashboard counted every Irish race as UK. The feed now names an Irish horse racing meeting `Thurles (IRE) 3rd Dec`. One rule decides for every name, whether the racecard, the catalogue or the fallback built it and including rows carried from an earlier feed: a plain track on the list of the 26 Irish racecourses in the new `irish_courses.py`. The racecard's country code is not the rule, because it exists only for captured races and would split a course between two countries; it audits the list instead, and a run carries a ⚠️ warning when the racecard shows an Irish meeting the list would miss or places a listed course elsewhere. Spellings not yet seen in racecard data are checked by that audit when they first race. The meta gains `irishMarkets`. `seed-venues` reads a tagged name as the plain track, so the venue store never holds the tag. A read-only rebuild from live stores changed only Irish names, each by the tag alone, with no warning. The shared feed fixture gains an Irish race; the dashboard that reads the feed takes the same files and tags its own history.
- **A lock file for the runtime dependencies.** `requirements.lock.txt` pins the exact version of every runtime package the scheduled job runs with. The dependencies in `pyproject.toml` are ranges or bare names, so until now nothing recorded what was installed and it could not be checked against vulnerability advisories. The first check of the installed set found certifi 2026.7.22 (GHSA-6q48-6c7w-9gw2); the lock pins 2026.11.20. `pip install -e .` still works as before; the README shows the pinned install, which is for Python 3.12 or newer on macOS or Linux.
- **Backups that cover the stores, go to more than one place and can be checked.** The one-way backup copied only the order snapshots and yearly archives, to one folder, and kept the newest few days. Three gaps followed: the stores under `.cache` (settlement status, commission, racecard, venue tracks) were not backed up although Betfair no longer answers for old markets; a fault unnoticed for longer than the retention was in every copy; and nothing could confirm a backup was restorable.
  - `paths.backup_dirs` adds further targets beside `paths.backup_dir`; each is independent.
  - Every target also receives a dated state bundle (`pipeline_state_YYYY-MM-DD.tar.gz`) holding the stores and any `paths.backup_extra_files`.
  - `paths.backup_retention` (`daily`, `weekly`, `monthly`) thins dated copies in tiers. Unset keeps the old newest-N rule.
  - Each target holds a `backup_manifest.json` with the backup time and the size and SHA-256 of every file, taken from the local source. The manifest itself, a few kilobytes, is the only thing a run reads back from a backup folder.
  - A new `backup` command backs up on demand, and `backup --verify` reads a target back against its manifest.
  - Each run keeps its own copy of the manifest it last wrote to each target (`<results_csv_dir>/.backup_manifests/`) and carries on from it when the target's manifest cannot be read. A cloud folder evicted to placeholders after a reboot refuses the read to a background process (Google Drive, 28 Nov 2026, five runs in a row); with the copy, checksums are carried forward and bundles are still thinned. Only a target with no copy warns as before.

  The backup now runs at the end of the run instead of straight after the CSV write, so the bundle holds the stores as the run left them. It stays best-effort: a failing target or a missing extra file is a ⚠️ warning, never a failed run. A backup still cannot see whether a sync client uploaded the folder; the README says how to check that from the cloud side.
- **A venue store, so racing markets keep their country.** The feed names a settled racing market from a bare venue and took its country from the racecard store, which forgets unbet markets after three days; a venue not raced in the last few days was country `Unknown`. A new `venue_tracks.csv` beside the racecard remembers every venue-to-track pairing a capture has shown, and a new `seed-venues --from-names CSV` command fills it from website-style market names. On a copy of live data, seeding left `Unknown` only on markets whose rows carry no venue at all.
- **Venues shared with the UK are told apart by start time.** Six horse racing venue names exist in both Australia and the UK (Ascot, Hamilton, Newcastle, Sandown, Warwick, York). In website history no Australian race at one of them settled after 10:22 UTC and no UK one before 11:58 UTC, so a start before 11:00 UTC is Australian and one from 11:30 to 21:30 UTC is UK; any other start, or a market with no advertised start time, stays `Unknown`. Greyhound venues and any other kind of shared name are not resolved this way. As a check, each run compares the commission rate on the last 60 days of these markets with the usual rate for racing outside Australia (Betfair charges Australian racing differently) and warns if more than a handful disagree. The rate is not used to assign the country, because only winning markets have one.
- **Breakouts in the DM report.** A named subset of bets, chosen by event type, side and order type in `credentials.json` (`report.breakouts`), gets its own section after Pending with bets, winners, gross, commission and net for Today, Yesterday, Week to date (Last week on Sundays), Month to date and Year to date. The definition lives in configuration, not code, so each installation chooses its own. Commission for a subset is an estimate, because Betfair charges per market: it is the market's charge less what the other bets would have been charged alone, so a losing bet beside a winning one shows a small negative commission. A market that lost overall, or won less than $1.00, has no usable rate of its own, and a saving there is priced at the median rate of the same sport's winning markets. A definition that cannot be read, or a breakout that cannot be computed, is announced in the report and never costs the account figures. See `docs/openclaw-dm-reporting.md`.
- **Hourly retries after a run that did not deliver.** A run that failed, or that succeeded without a fresh status check, commission read or results feed, used to wait for the next scheduled run, up to ten hours away, while the dashboard kept the old feed. A new `retry` subcommand, behind an hourly `com.betfair.results.retry` job (`schedule install-retry`, on the hour in every hour without a scheduled run), runs the pipeline again while the latest attempts asked for it. It stops after six failures in a row; scheduled runs continue and the first success re-arms it. Each attempt records `retry_wanted` in `run_history.jsonl`, which is the only state. Alerts say which failure in a row this is and whether a retry follows, and a success after failures posts one "recovered" message.
- **A results feed for the dashboard, replacing the manual website download.** Every run now ends by writing `market_results.csv` and `market_results.meta.json` to `<results_csv_dir>/` (new `market_results.py`). The feed has one row per finished market, with website-style name, settled time (UTC and Sydney), Betfair's whole-market gross, commission and net. A comparison against eleven months of website downloads showed the website download over-counting outrights that settle in stages and markets Betfair renamed, and missing a few non-racing markets, while the API figures agreed with it everywhere else to the cent. The feed uses the report's settlement gating and commission rules:
  - Partially settled markets and commission-unknown markets are held back.
  - A closed outright appears once, at its close.
  - A zero commission on a small win is judged by the same three-band rule as the DM report (see below), so the feed and the report never disagree.

  Gross and bet count come from the commission store, because where the canonical's per-bet sum differed (a handful of markets) the store matched the website each time. A run that cannot rebuild the feed keeps the old one and carries a ⚠️ warning, as does a market waiting more than 48 hours for commission. A new `export-market-results` subcommand rebuilds the feed from disk.
- **A zero commission on a small win is judged in three bands.** Betfair rounds commission to the nearest cent, so a charge under half a cent reads 0.00. Commission rates vary by market (roughly 3% to 10%), so whether a small win's charge rounds to zero depends on its rate, which isn't stored:
  - **Up to 10 cents:** zero is genuine, as before.
  - **10 to 15 cents:** zero is genuine only at the lowest rates, so it counts once read at least 24 hours after the market's last leg settled. Until then it is re-read like any placeholder. Before this change, an 11-cent win at a low rate stayed commission unknown indefinitely.
  - **Above 15 cents:** zero is always the pre-close placeholder.

  `commission.is_placeholder_commission` applies these bands for the DM report, the recent-market re-read and the results feed.
- **Racecard capture for full racing names.** `listMarketCatalogue` returns nothing for a settled racing market, even 2–6 hours later (none in a live check), and `itemDescription` names it only "18:01 Morphettville" / "Win". So a new `racecard.py` captures every racing market starting in the next 30 hours on every run, and from a new hourly `racecard` subcommand (`schedule install-racecard` installs `com.betfair.results.racecard` at :30 past each hour).
  - Full pages are halved until they fit under the 1,000-market cap.
  - The store keeps markets that were bet on, and drops the rest 72 hours after their start.
  - Names come from the racecard, then the catalogue cache, then a fallback from `itemDescription` with the track learned for that venue. An ambiguous or unseen venue gets country `Unknown`, because a name without brackets would count as UK on the dashboard. Sports keep their `itemDescription` names, which already match the website.
- **Per-market commission tracking.** The per-bet rows the downloader stores carry no commission — Betfair charges it per market, on the net winnings of the whole market — so a new `commission.py` reads `listClearedOrders` with `groupBy=MARKET`, which returns one row per market with the gross profit (equal to the sum of the per-bet profits) and the whole-market commission charged (0.0 on a losing or still-pending market). A new pipeline step (after the settlement-status step and before Azure publishing, in both `run` and `backfill`, on every run including an empty download) reads the window's grouped rows plus an explicit re-query of every market ever seen pending whose figure is not yet final, and persists them to `<results_csv_dir>/.cache/market_commission.csv`, upserting by market with the latest read winning. A new `backfill-commission --from YYYY-MM-DD --to YYYY-MM-DD` CLI subcommand (also `python -m betfair_results_downloader backfill-commission`) reads grouped rows for an explicit range with no bet download and no canonical rewrite, for backfilling the commission store after upgrading. On every run the step also re-reads, by explicit id, every canonical market settled in the last fortnight that the store has no usable row for (capped at 2,000 per run), so a window missed by a failed step heals on later runs. The step never fails a run; on error the run carries a ⚠️ warning and the report shows the affected markets as commission unknown until a later run re-reads them. CLOSED rows in `market_settlement_status.csv` are now kept for 400 days instead of 90, because the Year to date section needs a closed outright's pending/close timestamps for that long.

### Changed

- **Settings are read strictly, and a bad setting stops a command with exit 2.** The four switches that allow an Azure publish (`user.enable_azure_sql`, `user.dry_run`, `schedule.publish_to_azure`, `schedule.allow_azure_publish`) must now be JSON `true` or `false`. They were read with `bool()`, so the string `"false"` counted as true and `"dry_run": null` switched the dry run off. An absent or null switch still takes its default, the closed position. Numbers must be whole numbers within range: `schedule.max_backfill_days` 1 to 365 (zero made every run an empty success), `schedule.chunk_days` 1 to 90, `schedule.min_overlap_hours` zero or more, `user.snapshot_retention_days` and `user.canonical_archive_months` zero or more (zero still switches pruning or archival off). These checks now apply whether or not `schedule.enabled` is set, because every run reads the values. Times must be a 24-hour `HH:MM` with two digits each side; `99:99` passed before. They are used only when a launchd job is installed, so `schedule install` refuses a bad one, and a download refuses it only when `schedule.enabled` is true and otherwise warns. Unknown keys are still ignored, so a file written for an earlier version keeps working. **If a command now exits 2 after upgrading, the message names the setting to correct.**
- **A partial backfill exits 1.** `backfill` printed `OK` and exited 0 when the CSV was written but the Azure publish failed. It now prints `PARTIAL`, lists what failed and exits 1, as `run` already did.
- **Azure is contacted only when `user.enable_azure_sql` is true.** The run checkpoint (`dbo.ScheduleState`) was read and written whenever `azure_sql.server` was filled in, whatever the switches said, so a setup that copied the example settings with Azure off made database connections and reported each run as partial when they failed. With Azure off, the window comes from the canonical CSV as in any CSV-only setup.
- **`user.db_user_id` is checked before a publish, not after the download.** With all four switches open and no `db_user_id`, validation fails with exit 2. The README said `user_id` would be used in its place; it never was for publishing, and the README now says so.
- **A broken `secrets/credentials.location.json` is an error.** A pointer file that was not valid JSON, had no `path`, or named a path that could not be used was ignored silently and the tool fell back to `secrets/credentials.json`, a different file from the one chosen. Every command now exits 2 and says how to fix or remove the pointer.
- **Command-line values are checked before anything runs.** `schedule install --time 25:00` wrote an impossible time into the launchd job and `--time 7am` ended in a traceback; both are now refused, as are `--window` and `--tail` below 1. `dm-report --at` accepts a trailing `Z` on Python 3.10. `export-market-results` with no results directory exits 2 with a message. The help for `backfill` and `backfill-commission` says their dates are UTC days.
- **Less of a secret is printed.** `auth-test` showed the first and last two characters of the username and app key and a masked session token. It now shows the first two characters and the length, and only the length of the session token. A Slack token containing a space or line break is refused without being repeated, and a damaged `~/.betfair/slack.json` is named as the cause instead of "no token".
- **`schedule.history_file` is gone from the template and the README.** Nothing ever read it. The README no longer calls `schedule.enabled` a master switch: installing and uninstalling the launchd job is what starts and stops scheduled runs.
- **Examples are invented throughout, and leftovers are gone.** Comments, tests and this changelog now state the reason for a rule without quoting measurements, and tests use made-up ids, names, times and amounts. The one exception is the shared feed fixture under `tests/fixtures/feed_contract/`, which changes only together with the feed's consumer. Removed as unused: the legacy exploratory notebook, its `requirements.txt`, the Streamlit theme file left from the retired GUI, and the August 2026 review notes. `.gitignore` is rewritten without duplicates. No behaviour of any command changes.
- **Stricter checks, run on every push.** The lint rule set grows from the four pyflakes and pycodestyle groups to twenty-one families, including security (bandit), likely bugs (bugbear), naive datetimes and import order; each exception carries its reason, in `pyproject.toml` or beside the line it applies to. `mypy` now checks `src/` and CI fails on a type error. The test suite treats warnings as errors, which found a Slack retry that left the HTTP error response open on each failed attempt (now closed), and the two pandas calls that pandas 4 will refuse (`DataFrame.drop(inplace=True)` and a boolean `fillna` on a float column) are replaced. CI adds Python 3.11, a macOS job (the only platform the scheduler runs on), a vulnerability audit of the lock, least-privilege permissions and actions pinned by commit. A `dev` extra (`pip install -e ".[dev]"`) installs the tools with ruff and mypy pinned, `make check` runs the lint, format, type and test checks CI runs (`make audit` checks the lock), and Dependabot proposes updates weekly. No behaviour of any command changes, with one exception: an id that reads as infinity (`inf`) is now kept as a key like any other unusable id, where it used to raise a `TypeError`.
- **`pyproject.toml` declares what the code imports.** `requests` is imported directly and is now declared; `numpy` and `python-dateutil` were declared but never imported, and arrive through pandas as before. The lock is unchanged. The operating-system classifier says macOS.
- **The lock is refreshed.** pandas moves from 3.0.6 to 3.1.2, numpy from 2.5.3 to 2.6.0 and pyodbc from 5.3.0 to 5.5.0, with patch releases of charset-normalizer (3.5.3), idna (3.22) and urllib3 (2.8.1). Routine: none of the replaced pins had a known advisory. The lock still needs Python 3.12 or newer. pandas 3.1 warns about two calls it will refuse in pandas 4 (`DataFrame.drop(inplace=True)` in `downloader_core.py` and `fillna(False)` on a float column in `daily_dm_report.py`); both behave as before and are left for a change of their own.
- **The docs use an invented worked example and placeholder paths.** The example of a very high commission percentage in `docs/openclaw-dm-reporting.md` now uses round, invented figures, and this changelog names the old hardcoded folders as `<name>` placeholders.
- **python-dateutil 4.0.0 in the lock.** The lock moves from 2.9.0.post0 to 4.0.0, which drops `six` (removed from the lock) and adds `tzdata` (pinned at 2026.6). The code never imports dateutil; pandas uses it, and its declared range accepts 4. The `pyproject.toml` entry stays unpinned because dateutil 4 needs Python 3.11 or newer and the package still supports 3.10, where pip keeps resolving an older release. The full suite passes unchanged on the new lock.
- **Licence metadata in the form setuptools will keep accepting.** `pyproject.toml` declared the licence as a table (`license = { text = "MIT" }`) plus a licence classifier. setuptools warns on every install that both are deprecated and that builds using them stop being supported after 18 February 2027. The licence is now the SPDX string `MIT` with `license-files = ["LICENSE"]`, the classifier is gone, and the build requires setuptools 77, the first release that reads the new form. The installed metadata is unchanged in meaning (MIT, with the LICENSE file).
- **Alerts carry a short form of each error.** A Betfair API error renders as the call, every market id in the request, the error body and the full response again; one run on 17 Nov 2026 put about 20,000 characters of that into a single Slack alert. Run messages and alerts now say `APIError: SportsAPING/v1.0/listMarketBook returned UNEXPECTED_ERROR (ANGX-0006)`, a call that got no answer keeps its cause (`… failed: Read timed out`), an invalid response gives its size instead of its contents, anything else is cut at 200 characters, and an alert is capped at 3,000 overall. The full text is logged on the line after each warning.
- **The DM report is formatted for Slack.** The title and timestamp share the first line (`*Betfair results* · Wednesday 4 November, 6:00 AM`), so the push-notification preview says which report it is. Section headings and each Total line are bold. Every line now leads with net, the figure read first when Slack wraps the line on a phone: `• Horses: net $92.00 (gross $100.00, commission $8.00 · 8.0%)`. The commission rate still reads `n/a` when gross is zero or a loss, or when any market in the line is commission unknown. Plain `dm-report` stdout carries the same text, with Slack's `*` markers.
- **On Sundays the report shows Last week instead of Week to date.** The week starts at Sunday 12:00 AM, so on a Sunday Week to date only repeated Today. The finished Sunday-to-Saturday week takes its place, before Month to date and Year to date (which PR #37 limited to Sundays). `DailyDmReport` gains `last_week_start` and `last_week`.
- **Docs describe the Sunday gating and the new section order** (README and `docs/openclaw-dm-reporting.md`, flagged in Codex's review of PR #37), with weekday and Sunday sample output. They also correct the claim that month and year percentages settle to the effective commission rate: the percentage divides by gross net of losing markets, so a sport whose wins and losses nearly cancel can show a percentage in the thousands while the rate charged on its winning markets is about 5%.
- **`dm-report` shows commission and net alongside gross, and gains Month to date and Year to date sections.** Every breakdown line now reads `Total: gross $1,234.56, commission $98.76 (8.0%), net $1,135.80`, with the percentage being commission divided by gross profit for that sport and period, shown as `n/a` when gross is zero or a loss (Betfair charges on winning markets only, so the ratio has no meaning there) or when any market in the line is commission unknown. Commission is attributed to the window containing the market's latest leg, matching where Betfair places the grouped row, while gross stays per bet row as before. A window with markets that have no trustworthy commission figure — no row in the store, or a row read before the market closed — adds a line saying how many markets and that they are counted as $0.00. Two new sections, Month to date (since the 1st of the current month) and Year to date (since 1 January), sit after Today and before Pending, both Sydney time. The Pending section and Azure publishing (gross only, horses + greyhounds) are unchanged.

### Fixed

- **The test suite can no longer write into the live run history.** With no configuration loaded, a run records its failure in the checkout's own `outputs/`, and two tests of that path did so for real. Run from the checkout the jobs use, each pass of the suite added two "failed" rows the hourly retry counts: 36 rows on 29 Nov 2026, which read as 24 failures in a row and would have withheld retries after a genuine failure. A single pair after a success would instead have had the next hourly retry run the pipeline with nothing to retry. Every test now gets a temporary directory as the scheduler's default log directory, and the suite fails if it creates a run history in a checkout that had none.
- **A Homebrew upgrade can no longer take Azure publishing down with it, and says so if it does.** Microsoft's ODBC Driver 18 loads OpenSSL from Homebrew's unversioned `opt/openssl` directory and supports OpenSSL 1.0, 1.1 and 3.0 only. On 28 Nov 2026 a `brew upgrade` made `openssl` mean OpenSSL 4, and every run for the next fourteen hours failed to publish, until it was pointed back by hand.
  - `schedule install` and `schedule install-retry` now write `DYLD_LIBRARY_PATH` into the job, naming Homebrew's `openssl@3` directory, which dyld searches before the path the driver asks for. The install message says which directory was chosen, or that OpenSSL 3 was not found and the job is unguarded. Reinstall both jobs once to pick this up. The racecard job never connects to Azure and is unchanged.
  - `schedule status` has an `odbc openssl` line for each of the two jobs that is installed, saying which directory it is pointed at, that the setting is missing, or that the directory no longer holds OpenSSL 3 or belongs to the other architecture. Only the Homebrew matching the Python's architecture is used (Apple silicon under `/opt/homebrew`, Intel under `/usr/local`), since a process cannot load the other's libraries.
  - The alert named only "Client unable to establish connection", because the driver gives the cause on the first failed connection of a process and a run connects for its checkpoint before it publishes. The cause is now remembered and leads the publish failure message, with the fix, inside the part of the message an alert keeps. A job that already carries the setting is told to reinstall OpenSSL 3, since reinstalling the job would change nothing.
- **A backup target that stops responding can no longer hold a run up.** The backup was built never to fail a run, but it could still block one: on the first scheduled run against a new cloud-sync target the copies landed, then a directory listing of that folder did not return for 88 minutes. The run sat there holding the pipeline lock, with its Azure publish, history entry and report still to come, and the next scheduled run could not have started. A run now gives each target two minutes, then leaves it behind with a ⚠️ warning naming it and carries on with the other targets and the rest of the run. The `backup` command keeps no limit, for a first backup to a slow target.
- **`backup --verify` no longer fails on snapshots older than the manifest.** A folder that was already a backup target holds order snapshots no manifest ever recorded, and once the working directory has pruned its own copy no run can record a checksum for them, so verify failed that target until retention removed the file. Such a snapshot or archive is now read to the end (its gzip CRC is the integrity check) and printed as a note. A state bundle the manifest does not list still fails, because only the manifest says whether a bundle holds every store.
- **A pool-bet event no longer makes its venue's country ambiguous.** Events such as "Kempton (RFC)" were read as a second country for Kempton, so once the racecard had shown one, every fallback name for that venue became `Kempton (Unknown)`. A bracketed event on a British or Irish meeting is now skipped as evidence whatever its tag. Where the racecard files a neighbouring course under a venue (a Vaal card under Turffontein), the venue's own track is used.
- **A market caught mid-settlement keeps its real settled time in the feed.** Any market a run had once seen open was dated at the run that later observed it closed, up to ten hours after the fact. That is right for an outright whose last leg is weeks older than its close, but most such markets on a live store were ordinary markets a run happened to catch between legs, some of them pushed onto the next day. The status file now records when each market was last seen open (`lastPendingUtc`), which with the observed close brackets the real one. The feed uses the last leg's own time unless a run still saw the market open more than an hour after that leg, in which case the leg was an interim one and the observed close stands. `dm-report` is unchanged and totals are unaffected. On the first run after this change those markets move up to 10 hours earlier in the feed, and a fallback-named race among them can change the date in its name; the dashboard updates them in place by `marketId`. Rows already carried forward from the archives keep the date they had.
- **`export-market-results` no longer makes a stopped downloader look fresh.** The meta gains `lastDownloadUtc`: a run sets it, a rebuild from disk carries the previous value forward, and it is `null` until a run has stamped the feed (so `export-market-results` run after upgrading and before the next run leaves the dashboard refusing the feed until that run). `generatedUtc` still moves on every write. The dashboard judges the feed's age by the new field.
- **The feed is pinned as a contract with the dashboard.** `tests/test_feed_contract.py` builds the feed from fixed, invented inputs and requires it to equal `tests/fixtures/feed_contract/` byte for byte; the dashboard tests against a copy of the same files.
- **`schedule install` replaces a loaded job instead of failing on it.** A reinstall with new times wrote the plist and then failed on "service already loaded", so launchd kept the old times while `schedule status`, which reads the file, showed the new ones. The installer now boots out any loaded copy first, as `install-racecard` already did, and tries the bootstrap once more if launchd refuses it straight after. If the old job was unloaded and the new one still did not load, both installers say that no scheduled job is loaded, since a job that never runs can never alert.
- **An unreadable profit is no longer a silent $0.00 in the DM report.** A profit cell that is blank or not a number still counts as zero so the sums work, but the report now carries `⚠️ N bet rows have an unreadable profit (counted as $0.00); oldest settled <date>` under the title. No row of the live canonical was affected when this was added; it is for the day one is.
- **Docs and small corrections.** The README's `run` steps now include the racecard capture and the results feed; the CLI docstrings list every subcommand and schedule action; a status-step callback failure is logged instead of swallowed; `schedule install` no longer reads a `--python` option that never existed.
- **Two downloader commands can no longer overwrite each other's files.** `run`, `backfill`, `backfill-commission` and `export-market-results` each read a file, change it and replace it, with nothing to stop two of them overlapping: a manual backfill still running when the 06:00 job fired would have had one side's rows dropped by the other's write, and still printed OK. They now share one lock per results directory (`run_lock.py`, an advisory `flock` on `<results_csv_dir>/.pipeline.lock`, or `msvcrt.locking` on Windows, released when the process exits or is killed). A `backfill`, `backfill-commission` or `export-market-results` that finds it held fails at once and names the holder; `run`, which is the unattended scheduled job, waits up to ten minutes first, then fails, alerts and leaves the window to the next run. The hourly `racecard` job keeps its own store lock and never queues behind a backfill.
- **Slack alerts no longer lose text in angle brackets.** Slack reads `<...>` as link or mention syntax, so an exception such as `<urlopen error [Errno 8] ...>` vanished from the failure alert that reported it. Everything the CLI posts is now escaped for `&`, `<` and `>` (`slack_notify.escape_mrkdwn`).
- **Tiny wins no longer read as commission unknown.** The placeholder rule added in PR #35 treated any winning market stored with zero commission as a pre-close reading, but a win of 9 cents or less is charged 0.00 once Betfair rounds, so genuine zeros were reported as unknown and the Year to date percentages rendered `n/a` for horses and greyhounds. The rule (now `commission.is_placeholder_commission`, shared by the report and the recent-market seed) applies only to wins above 10 cents.

## [0.8.0] - 2026-09-06

Per-market settlement status and an all-sports daily report (PRs #31, #32, #33).

### Added

- **Per-market settlement status.** Betfair settles the losing runners of an outright/tournament market as they are eliminated, so `listClearedOrders` delivers "settled" bets for a market whose outcome is still open (a tournament winner market can settle bets at several times while most of its runners are still active), and cleared orders carry no market status to tell the two cases apart. A new pipeline step (`market_status.py`, after the CSV write and before Azure publishing, in both `run` and `backfill`) asks `listMarketBook` about every market the download window touched, every market still recorded as pending, and every canonical market settled in the last 14 days with no record yet, and persists the observations to `<results_csv_dir>/.cache/market_settlement_status.csv`. Absent markets are recorded as CLOSED (open markets are always returned; closed ones age out of the book after a variable period), provisionally: they are re-checked for 48 hours so one dropped response row cannot permanently mark a live outright final. The first-run seed is capped at 2,000 markets per run. The step never fails a run; on error the run carries a ⚠️ warning and the report treats that window's markets as final until the next run re-checks.
- **`dm-report` covers every sport and holds back partially settled markets.** Horses and Greyhounds are always shown, then one line per other sport with a settlement in the window, ordered by absolute profit (sport names from an expanded Betfair event-type map in `reporting/schema.py`). Any market not yet CLOSED is held out of every total and summarised in a new "Pending (partially settled, not counted above)" section. A market seen pending and later observed CLOSED counts all of its bets on the day the pipeline first saw it CLOSED (Sydney time), so early-settled legs are not lost in weeks already reported; a market CLOSED at first sight (racing, match odds) keeps its original settled date, so racing reporting is unchanged. Markets with no status record count as final, exactly as before. Azure publishing remains horses + greyhounds only.
- **`dm-report` has a Yesterday section.** The full previous Sydney calendar day, with the same per-sport breakdown as the other sections, placed between Week to date and Today. It is a closed day, so the 6:00 AM and 7:35 PM reports agree on it, and it ignores the week boundary (on a Sunday it is last week's Saturday). Partially settled markets are held out of it like everywhere else.

### Changed

- **Documentation refresh and repo health.** README repository structure now matches the tree (`betfair_net.py`, `slack_notify.py`, `scheduler/time_semantics.py`, the `reporting/` modules, `docs/`, `notebooks/`), the feature list covers settlement gating and the all-sports report, the completed scheduled-downloads roadmap is retitled as rollout history, and Troubleshooting gains a Reports section. CONTRIBUTING documents the pull-request workflow (branch, tests, local gates, CI, Codex review loop, merge). Python 3.14 — the interpreter the production launchd job runs — joins the CI matrix. The one stale merged remote branch was deleted.
- **`decimal_key` moved from `downloader_core._decimal_key` to `csv_utils.decimal_key`**, so `market_status.py` can share the same numeric-key matching (float-damaged marketId spellings, e.g. `1.2515001` for `1.251500100`) without importing `downloader_core`. `downloader_core._decimal_key` remains as an alias.

## [0.7.0] - 2026-08-23

Full-repository code review and remediation (PR #13). The review document
with findings and rationale was kept at `docs/reviews/2026-08-23-full-code-review.md` (removed since).

### Fixed

- **Failed Azure publishes were recorded as published.** `publish_to_azure_sql` swallows its own exceptions into the result, and the scheduler read `attempted` as success — so a persistently failing publish still produced `azure=published` in `run_history.jsonl` and advanced `ScheduleState`. `AzurePublishResult` now carries `ok` (attempted = writes tried, ok = no error) and a failed publish records the run as `partial`.
- **Failed scheduled runs never reached `run_history.jsonl`.** Only the auth step was guarded; a download/enrich/CSV exception crashed the process before history was appended. `_run_pipeline` now converts any unhandled error into a failed `RunResult`, so every attempt — success or failure — is recorded.
- **Sub-second blind spot at download-chunk boundaries.** Chunks ended at `23:59:59` and the next began at `00:00:00`; orders settled inside that final second could be skipped. Windows are now half-open and contiguous (each chunk's exclusive end is the next chunk's start), and date ranges cover the final day through to midnight. Scheduled runs were protected by the 2-hour overlap; `backfill` was not.
- **Empty downloads advanced the settled-timestamp checkpoint to "now".** An empty run confirmed nothing but still asserted coverage. The runner now passes no checkpoint, and the `ScheduleState` MERGE keeps the stored value (`LastConfirmedSettledAtUtc` is now monotonic non-decreasing; the MERGE also runs `WITH (HOLDLOCK)` to close the classic two-machine upsert race).
- **`dm-report` headings broke on Windows** — `%-d`/`%-I` are glibc-only strftime codes; the heading is now formatted portably with identical output.
- **`run`/`backfill` never validated credentials.** The schedule-section validation (cert files present, timezone, HH:MM formats, bounds) only ran from GUI-era dead code. Both commands now validate up front and exit 2 with the collected errors.
- **Missing `pyodbc` produced a cryptic publish error** (`'NoneType' object has no attribute 'connect'`); the publisher now reports an actionable install message.
- **cron installer ignored retry-time minutes** — all retries were forced onto the primary time's minute. Times are now grouped by minute (one cron line per distinct minute), with backward-compatible replacement of old-format crontab entries.

### Added

- **`audit` CLI subcommand** — `betfair-results audit [--window DAYS]` reports missing settled-date gaps in the canonical CSV with ready-to-run backfill suggestions (exposes the existing `audit.py` analysis).
- **Enrichment retry + salvage** — `listMarketCatalogue` calls get the same TIMEOUT_ERROR retry/backoff as cleared orders; a mid-fetch failure caches and merges the rows fetched so far and is reported in the result instead of aborting the run. Enrichment failure is non-fatal to scheduled runs (CSVs are still written).
- **`LICENSE` (MIT)** and project metadata (license, authors, classifiers) in `pyproject.toml`.
- **Pinned ruff lint rule selection** in `pyproject.toml` so CI lint results no longer change when a newer ruff ships different defaults (ruff 0.16 broke previously-green runs with 216 new-rule findings).
- **CI hardening** — `ruff format --check`, Python 3.13 in the test matrix.

### Removed

- **The caller-less GUI-era layer**: `run.py`, `pipeline.py`, `recommend.py`, `state.py` (run_state.json persistence), `run_logging.py`, and the unused `reporting/io.py` helpers, plus their tests. The headless scheduler path (`__main__` → `scheduler/runner`) is the single pipeline. This also removes a latent bug: `run_state.json` persistence had silently failed on every run since 0.5.0 (datetimes handed to `json.dumps`).
- **`DownloaderConfig` and the inert `user.days` / `include_horses` / `include_greyhounds` settings.** Downloads always fetch all settled orders; Azure publishing is fixed in code to horses + greyhounds (`DEFAULT_AZURE_EVENT_TYPE_IDS`). Old credentials files with these keys remain valid — the keys are ignored.
- **`schedule.min_coverage_overlap_days`** — parsed but never used since the timestamp-checkpoint redesign; `min_overlap_hours` is the real overlap control.
- **Marker-era remnants** — `RunResult.skipped` / `skip_reason` and `check_today_success_marker` (markers are write-only audit artifacts; they stopped gating runs in 0.5.x).
- **Hardcoded personal paths** — the `C:/Users/<name>/OneDrive` Windows candidate in `paths.py` and the absolute developer paths in `scripts/render_dm_report.sh` (now repo-relative with env overrides).
- **`SQLAlchemy` from `requirements.txt`** — nothing imports it.

### Changed

- The three duplicated Azure ODBC connection-string builders are consolidated into `azure_common.build_conn_str`.
- `DownloadResult.from_utc`/`to_utc` are typed (and populated) as `datetime`, matching reality.

### Clarified

- The 0.6.0 note "`itemDescription` is no longer downloaded" was superseded shortly after by PR #10, which re-enabled `include_item_description=True` and flattens the blob into `evt_*`/`mkt_*`/`runner_name`/`market_type` columns instead of storing raw JSON. Current behaviour: itemDescription **is** downloaded and flattened; catalogue enrichment coalesces in as a fallback.

### Removed (pre-review cleanup)

- **Tkinter GUI** (`gui_app.py`) and **Streamlit reporting dashboard** (`reporting_app.py`, `reporting/ui.py`, `reporting/filters.py`, `reporting/exports.py`, `reporting/transforms.py`, `reporting/pages/`, plus the never-imported `reporting/derive.py` and `reporting/metrics.py`). The project is headless-only: CLI subcommands plus scheduled jobs. The `dm-report` path (`reporting/daily_dm_report.py`, `io.py`, `schema.py`) is unchanged.
- **`streamlit`, `plotly`, and `pytz` dependencies** — the GUI/dashboard consumers are gone and the single `pytz` use is replaced with stdlib `zoneinfo`.
- **Completed one-off scripts** — the itemDescription backfill/enrichment set and the Azure remediation wrapper scripts (logic lives on in `azure_remediation.py` and git history). The tested `ScheduleState` DDL scripts and `render_dm_report.sh` remain.
- **Per-version `RELEASE_NOTES_*.md` files** — release notes are now sections in this changelog.

### Fixed (pre-review cleanup)

- **Unused imports in `scripts/backfill_item_descriptions.py`** that broke CI lint on `main` (ruff F401).
- **Timestamp parsing warning** — the archival and dedupe sort-key paths now parse round-tripped CSV timestamps with `format="ISO8601"`, handling both historical renderings of the same instant (`2026-07-13 04:58:46+00:00` and `2026-07-13T04:58:46Z`) without the per-element dateutil fallback.

---

## [0.6.0] - 2026-07-09

Data lifecycle management. Unbounded full-copy snapshots (tens of gigabytes) had pushed the OneDrive-hosted results folder into dataless placeholder eviction, taking down both scheduled downloads (cert reads) and DM reports (CSV reads). This release keeps the results folder permanently small.

### Added

- **Snapshot retention** — dated snapshots beyond `user.snapshot_retention_days` (default 14) are deleted after each run (`prune_snapshot_files`). `0` disables.
- **Snapshot compression** — snapshots are written as `cleared_orders_cleaned_YYYY-MM-DD.csv.gz` (~18× smaller). Opt out with `user.compress_snapshots: false`.
- **Yearly canonical archival** — rows settled more than `user.canonical_archive_months` ago (default 12) move from the canonical CSV into `cleared_orders_archive_YYYY.csv.gz`, deduplicated on `betId` and safe to re-run after a partial failure (`archive_old_canonical_rows`). `0` disables.

### Changed

- **`itemDescription` is no longer downloaded** (`include_item_description=False`). The JSON blob accounted for ~45% of canonical file size on disk and nothing downstream reads it — event/market names come from the enrichment columns. The presence smoke-check was removed with it. Existing canonical files keep the column until manually stripped; new rows simply won't have it.
- README recommends storing Betfair certs in a local non-cloud-synced directory (e.g. `~/.betfair/certs`) — cloud sync clients can evict cert files to online-only placeholders, breaking non-interactive login with `OSError: [Errno 11] Resource deadlock avoided`.

### Fixed

- **`scripts/azure_upgrade_schedulestate.py` could never succeed** — it sent the `ALTER TABLE`s and the backfill `UPDATE`s as a single T-SQL batch, which SQL Server rejects at compile time (`Invalid column name`) because the `UPDATE` references columns added earlier in the same batch. The DDL and backfill now run as separate batches. Anyone running the intraday scheduler (0.5.x June builds) should re-run this script: until it succeeds, every scheduled run logs `Failed to upsert ScheduleState` and the Azure checkpoint silently never advances.

### Upgrade notes

- Existing uncompressed snapshots are pruned by the retention policy as new runs happen; no manual cleanup is required (deleting old ones by hand reclaims space immediately).
- If the results folder syncs via OneDrive/iCloud: keep the sync client running at login, consider pinning `cleared_orders_cleaned.csv` and `run_state.json` ("Always Keep on This Device"), and store certs in a local non-synced directory.

---

## [0.5.1] - 2026-04-19

### Removed

- **Google Sheets publishing** moved to the `feature/google-sheets` branch as an optional enhancement. `sheets_publish.py`, `market_approval.py`, `scripts/setup_sheets.py`, the `publish-sheet` CLI subcommand, the scheduler's Phase 5 auto-publish, the `google_sheets` config block, and the `gspread` / `google-auth` dependencies are all removed from `main`. Restore by merging `feature/google-sheets`.
- Duplicate `normalize_log_line` definition in `gui_app.py` (now imports from `run_logging.py`, which was the more complete implementation).

### Added

- **GitHub Actions CI** (`.github/workflows/ci.yml`) — runs `ruff check` and `pytest -q` on every push and PR to `main`, across Python 3.10 and 3.12.
- **`RELEASE_NOTES_v0.5.1.md`** — per the release process documented in `CONTRIBUTING.md`.

### Fixed

- `tests/test_run_logging.py` imports `normalize_log_line` from `run_logging` (matching its own name) rather than from `gui_app`, so the test suite no longer pulls in `tkinter` at collection time — required for headless CI.

---

## [0.5.0] - 2026-04-06

Scheduled automatic downloads with gap detection, multi-window retry, cross-platform installers, and Google Sheets publishing.

### Added

- **Cert-based non-interactive Betfair authentication** (`scheduler/auth.py`). Enables fully headless `client.login()` using a client certificate pair stored in a user-configured directory, via the new `betfair.certs_dir` credentials field.
- **Chunked date-range download** (`downloader_core.fetch_cleared_orders_df_range`). Accepts explicit `date`/`datetime` endpoints, splits into safe Betfair `settledDateRange` windows (default 30 days per chunk), and supports reusing a pre-authenticated `APIClient` to eliminate double-login during enrichment.
- **Package CLI entry point** — `python -m betfair_results_downloader` (and the `betfair-results` console script after `pip install -e .`). Subcommands: `auth-test`, `run`, `backfill`, `schedule`.
- **`ScheduleConfig` dataclass** (`config.py`) — frozen dataclass with all scheduled-download settings.
- **`parse_schedule_config(creds)`** (`config.py`) — parses the `schedule` block from a credentials dict with all defaults applied.
- **Schedule validation in `validate_credentials`** (`secrets.py`) — validates certs, timezone, times, backfill limits when `schedule.enabled=true`.
- **`scheduler/state.py`** — `read_schedule_state`, `upsert_schedule_state` (MERGE), `append_run_history` (JSONL), success markers. Azure failures caught gracefully.
- **`scheduler/gap_detector.py`** — three-level cascade: Azure state → CSV max settledDate → cold-start fallback. Caps at `max_backfill_days`, applies overlap re-pull.
- **`scheduler/runner.py`** — `run_scheduled()` and `run_backfill()`. Four-gate Azure publish model.
- **`schedule` CLI subcommand** — `install`, `uninstall`, `status`, `logs --tail N` with `--time`/`--retries` overrides.
- **Platform installers** — macOS launchd, Windows Task Scheduler, Linux systemd --user, Linux cron fallback.
- **`scripts/azure_create_schedulestate.py`** — idempotent DDL for `dbo.ScheduleState`.
- **`credentials.template.json`** updated with full `schedule` block.
- **Cross-platform path resolver** (`paths.py`) — OneDrive-aware `get_results_database_dir()`.
- **Comprehensive documentation** — README with cert enrollment guide, CLI reference, configuration reference, platform notes, troubleshooting.
- **Google Sheets publishing** (`sheets_publish.py`, `market_approval.py`) — market-level results uploaded to a Google Sheet with sport-based approval workflow (racing + soccer auto-approved, others require manual review). Incremental sync by `marketId` — inserts new markets, updates changed profits, leaves unchanged markets alone.
- **`publish-sheet` CLI subcommand** — interactive or non-interactive market approval and upload. Supports `--tab` and `--no-interactive` flags.
- **Scheduled Sheets auto-publish** — `runner.py` Phase 5 auto-publishes approved markets after each download when `google_sheets` is configured.
- **`scripts/setup_sheets.py`** — one-command setup for Google Sheets credentials.

### Changed

- `fetch_cleared_orders_df` is now a thin delegator over `fetch_cleared_orders_df_range`. Chunking is a transparent robustness improvement.
- `enrich_with_market_catalogue` accepts an optional `api_client` parameter so headless callers can reuse a single authenticated session.
- Enrichment cache moved from `<repo_root>/outputs/` to `<results_csv_dir>/.cache/` (from remote 0.4.0 merge).

### Fixed

- Gap detector reads the canonical CSV directly instead of delegating to `recommend_lookback_days()`, which was polluted by stale GUI `run_state.json` — prevented unnecessary multi-day backfills.
- Gap detector and runner share a single `resolve_results_dir()` function in `paths.py` — eliminates divergence when `paths.results_csv_dir` is empty.
- Reconciled scheduler with remote 0.4.0 API changes (`enrich_with_market_catalogue` parameter rename `repo_root` → `cache_dir`).

---

## [0.4.0] - 2026-02-15

- Lookback v2: recommends days based on missing settled-date gaps, run_state watermark, or CSV heuristics
- GUI workflow clarified with step-by-step guidance and buttons placed by task area
- Run logs saved per execution for reproducible debugging
- Manual override is explicit via checkbox, defaulting to auto lookback
- Reporting Dashboard added (Streamlit): overview, daily, and weekly pages

## [0.3.0] - 2026-01-19

- Added Azure Tools GUI (health check, backup, normalize, scoped index, cleanup wizard)
- Hardened Azure publishing invariants with scoped uniqueness enforcement
- Added remediation module and script wrappers for safe recovery
- No changes to core downloader behavior

## [0.2.0-gui] - 2026-01-05

- GUI-first downloader with smart lookback and publish-only Azure
- Smart lookback recommendation based on latest settledDate in canonical CSV
- Publish-only Azure button allows publishing from canonical CSV without downloading
- Cleared orders now capture Betfair itemDescription metadata
