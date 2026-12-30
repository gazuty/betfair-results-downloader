# DM Reporting

This feature adds a repo-native reporting path for rendering the daily DM
report. `dm-report` prints the report so that any agent or scheduler you
choose can deliver it; `dm-report --post-slack` offers direct delivery as well. See
[Direct Slack delivery](#direct-slack-delivery) for why, and for the trade-off
that change makes against the design intent below.

## Design intent

The repository remains responsible for:

- reading the canonical cleared-orders CSV
- normalizing timestamps into Australia/Sydney time
- computing reporting windows
- formatting a stable human-readable report

Your delivery agent (any assistant, bot or scheduler that can run a command
and send a message) remains responsible for:

- deciding when to run the report
- delivering the message to the user in the active chat channel

This keeps messaging transport outside the downloader runtime and avoids
storing chat-delivery logic in the core pipeline.

That separation still holds for the pipeline itself: `downloader_core` and
`scheduler/runner` contain no delivery logic, and plain `dm-report` still
only prints to stdout. Delivery is opt-in, confined to `slack_notify.py`,
and reached only via the `--post-slack` flag described below.

## Reporting windows

For a report run at a given Sydney-local timestamp, the sections appear in
this order:

- **Today** starts at the current day at `12:00 AM`
- **Yesterday** is the full previous calendar day, `12:00 AM` to `12:00 AM`
- **Week to date** starts at the most recent Sunday at `12:00 AM` (Monday
  to Saturday only)
- **Last week** is the previous full week, Sunday `12:00 AM` to Sunday
  `12:00 AM` (Sundays only, in place of Week to date)
- **Month to date** starts at `12:00 AM` on the 1st of the current month
  (Sundays only)
- **Year to date** starts at `12:00 AM` on 1 January (Sundays only)
- **Pending** closes every report

Sunday is the week-boundary checkpoint. Week to date would only repeat
Today on a Sunday, because the week starts at Sunday `12:00 AM`, so the
finished week takes its place. Month to date and Year to date are left off
Monday to Saturday: they add weight to a twice-daily message without being
actionable on a weekday. The `DailyDmReport` object still carries every
window on every day; only the rendered text is gated.

Today, Week to date, Month to date and Year to date end at the report
timestamp. Year to date also reads the yearly archives
(`cleared_orders_archive_YYYY.csv.gz`) for rows settled since 1 January
that `user.canonical_archive_months` has already moved out of the rolling
canonical, so a short archive window does not understate it. Yesterday is a closed day, so the 6:00 AM and 7:35 PM reports show
the same figures for it, and it ignores the week boundary: on a Sunday it is
the previous week's Saturday. Month to date and Year to date exist because
commission is only meaningful summed over a period, not per bet — see
[Commission](#commission) below.

All sports are included. Each breakdown always shows **Horses** and
**Greyhounds** (even at `$0.00`), followed by one line per other sport that
had a settlement in the window, ordered by absolute profit with ties broken
alphabetically. Sport names come from the expanded Betfair event-type map in
`reporting/schema.py`; an id not in that map renders as `Other (<id>)`.

## Settlement status gating

Betfair settles the losing runners of an outright or tournament market as
they are eliminated, so `listClearedOrders` can deliver "settled" bets for a
market whose outcome is still open — a tournament-winner market can settle
lay bets over several timestamps spanning weeks while most of its runners
are still active. Cleared orders carry no market status, so those rows are
indistinguishable from a finished market on their own.

The pipeline (`market_status.py`, run after the CSV write and before Azure
publishing, in both `run` and `backfill`) asks Betfair's `listMarketBook`
about every market it has reason to care about and records what it hears in
`<results_csv_dir>/.cache/market_settlement_status.csv`: a `status` of OPEN
or SUSPENDED means the market is still only partially settled; CLOSED means
it is fully settled. A CLOSED market stays in `listMarketBook` for a
variable period (most racing markets were still returned two weeks after
settlement, a minority were gone within a day), after which it is simply
absent — open markets are always returned, so for an id that came from a
cleared order, absence is recorded as CLOSED too. That recording is
provisional: a market closed by absence is asked about again on each run
for the next 48 hours, so a single dropped row in a response cannot
permanently mark a live outright as fully settled. Because retention cannot
be relied on, the check runs in every pipeline run — including a run whose
download returned no rows, which is usually the run that finally sees a
long-open outright CLOSED.

This is essentially a non-racing phenomenon: no horse or greyhound market
has been observed to settle over more than a day, while most soccer,
tennis, golf, AFL, cycling, GAA, and politics outright markets do.

`dm-report` uses that file to hold every non-CLOSED market's rows out of
every total, and summarises them in a final
"Pending" section instead:

```text
*Pending* (partially settled, not counted above)
• 2 markets, $17.40 settled so far — each counts in full on the day it closes
```

or `• None` when nothing is pending. The pending amount is deliberately not
bounded by the week: it is everything Betfair has settled on those markets
since they opened, and the whole amount lands in Today on the day the
market closes.

A market that was seen pending and is later observed CLOSED has all of its
bets counted on the day the pipeline first observed it CLOSED (Sydney
time) — not scattered across the days on which Betfair actually settled
each leg — so early-settled legs of an outright are not lost in reports
that already went out for those weeks. A market that was CLOSED the first
time the pipeline ever looked at it (racing, match-odds markets) keeps its
original `settledDate`, so racing reporting is unchanged. If a market stays
partially settled for longer than `user.canonical_archive_months`, its early
legs sit in the yearly archives rather than the canonical; the report reads
them back for every market that was ever seen pending, so both the Pending
amount and the close-day total cover the whole market.

A market with no row in the status file at all — the file is missing,
unreadable, or the status step hasn't reached it yet — counts as final,
exactly as it did before this feature existed. A status-step outage
therefore degrades the report to its old (pre-gating) behaviour rather than
reporting `$0.00` for the affected markets.

`dm-report --csv PATH` looks for the status file at `<directory of
PATH>/.cache/market_settlement_status.csv`. If that file exists but can't be
read, the report logs a warning and treats it as absent (same
degrade-to-old-behaviour rule).

## Commission

The per-bet rows the downloader stores carry no commission at all — Betfair
charges it per market, on the net winnings of the whole market, so there is
no per-bet figure to show. `commission.py` reads `listClearedOrders` with
`groupBy=MARKET` instead, which returns one row per market with the gross
profit (equal to the sum of the per-bet profits) and the commission charged
on that market (`0.0` on a losing or still-pending market). The pipeline
step (run after the settlement-status step and before Azure publishing, in
both `run` and `backfill`, on every run including an empty download) reads
that grouped endpoint for the run's window and persists the observations to
`<results_csv_dir>/.cache/market_commission.csv`.

The grouped row sits at the market's *latest settled leg*, so `dm-report`
attributes a market's whole commission to the window containing that leg,
using the `settledDateUtc` the store recorded rather than the latest
canonical row: a report rendered for an earlier time (`--at`) has dropped
the rows after its cutoff, and a figure read after the cutoff is reported
as unknown for that time instead of landing on an earlier leg.
Gross stays per bet row, exactly as before: a racing market whose legs
straddle midnight has yesterday's gross in Yesterday and today's in Today,
with the commission in Today. A market
that is still only partially settled reports commission `0.0` until it
closes — that reading is a placeholder, not the answer — so every market the
status file has ever seen pending is asked about again by explicit id until
a read is taken after the observed close. Grouped rows are available for
about a year back, the same depth as the per-bet rows, so
`backfill-commission` can fill the whole canonical after an upgrade.

Commission rates vary by market and are not recoverable once a market has
left the catalogue, so the store only ever holds amounts; `dm-report`
derives the effective percentage at the sport-and-period level, never per
market. A window's commission percentage is commission divided by gross
profit for that sport and period, shown as `n/a` when gross is zero or a
loss — Betfair charges commission on winning markets only, so the ratio has
no meaning for a losing period — and also when any market in that line is
commission unknown, since a rate over a partly missing numerator would read
as real. Over a single day the ratio is also distorted by markets whose legs
straddle midnight (gross is per leg, commission lands with the latest leg).
Over a longer period it is still not the rate Betfair charged: gross is net
of losing markets, while commission is charged only on winning ones, so a
sport whose losses nearly cancel its wins shows a very high percentage. As an
invented example: a sport with $20,000.00 of winning markets charged at 5%
pays $1,000.00 commission; if its losing markets leave only $100.00 gross,
the period reads 1000.0%.

A window the step missed (Betfair unreachable at 06:00, say) heals itself:
on every run the step also reads, by explicit id, every canonical market
settled in the last fortnight that has no usable row in the store, newest
first and capped at 2,000 per run. A stored row that predates a leg the
canonical holds counts as unread for that purpose (the step failed when
that leg settled), and so does a row that shows zero commission against a
win of more than 10 cents that has not been confirmed (Betfair rounds
commission to the nearest cent: a zero is genuine up to 10 cents, accepted
from 10 to 15 cents once read a day after settlement, since only the lowest
rates round that to zero, and never genuine above 15 cents): Betfair charges on
every winning market, so that reading is the pre-close placeholder of a
market the status step had not yet recorded as pending (it had failed that
run), and it is read again until the final figure appears.
`backfill-commission` does the same for any range at once.

A market counts as **commission unknown** when the store has no row for it;
when — for a market the status file ever saw pending — its row was read
before the close was observed (a stale `0.0` placeholder); when the store
row predates a leg the canonical already holds; when the row shows zero
commission against a win above 15 cents, or against a 10-to-15-cent win
read less than a day after settlement (either may be the pre-close
placeholder; Betfair rounds commission to the nearest cent, so smaller wins
can genuinely be charged 0.00); or when the store row's
settlement is after the report's `--at` cutoff. Unknown markets
contribute `$0.00` to their section's commission and net, and the section
adds a line saying how many markets are unknown:

```text
• ⚠️ Commission unknown for 2 markets (counted as $0.00)
```

`dm-report --csv PATH` looks for the commission store at `<directory of
PATH>/.cache/market_commission.csv`. If that file is missing or can't be
read, every market is reported commission unknown rather than
commission-free.

## Breakouts

A breakout reports a named subset of bets on its own lines, after Pending, so one group of bets can be followed apart from the rest of the account. Breakouts are defined in `credentials.json`, never in code, and the report shows none unless at least one is configured:

```json
"report": {
  "breakouts": [
    {"name": "Soccer lays", "event_type_id": 1, "side": "LAY"}
  ]
}
```

`event_type_id` (a whole number), `side` and `order_type` are matched against the canonical's `eventTypeId`, `side` and `orderType` columns, text ignoring case. Each is optional, but an entry needs a `name` and at least one of them. Each breakout adds one section:

```text
*Soccer lays* (commission estimated)
• Today: net -$20.00 (gross -$20.00, commission $0.00) · 2 bets, 0 winners
• Yesterday: net $47.00 (gross $50.00, commission $3.00) · 5 bets, 3 winners
• Week to date: net $27.00 (gross $30.00, commission $3.00) · 7 bets, 3 winners
• Month to date: net $94.00 (gross $100.00, commission $6.00) · 20 bets, 11 winners
• Year to date: net $188.00 (gross $200.00, commission $12.00) · 40 bets, 22 winners
```

All five periods appear every day (on Sundays Last week takes the place of Week to date, as in the main sections). Bets, winners and gross follow each bet's settled time; partially settled markets are held out exactly as they are above. A winner is a bet with a profit above zero.

**Commission is an estimate.** Betfair charges commission per market on the net winnings of every bet in it, so a subset of bets has no commission of its own. The figure is what the market was charged less what its other bets would have been charged without the breakout:

- **On a winning market** the market's own rate is known (commission divided by gross), so the breakout carries the charge in proportion to its share of the winnings, and all of it when the other bets lost. A market that won less than $1.00 is priced at the typical rate below, because commission is rounded to the cent and the ratio on a few cents is noise.
- **A losing breakout bet in a winning market** reduced the charge, so it counts as a small negative commission at that market's rate.
- **On a market that lost overall** nothing was charged. If the other bets would have won without the breakout's losses, the commission they would have paid is counted as saved, priced at the typical rate: the median over that sport's winning markets on file.

A period's commission can therefore be negative, and no percentage is shown. A market whose commission is not known yet, or whose saving has no typical rate to be priced with, counts as $0.00 and the line ends `⚠️ commission unknown for N markets`. Bets in a partially settled market appear in no breakout line until the market closes; the Pending section above counts them.

A breakout is an optional extra and never costs the report. An entry that cannot be read (a misspelt setting, no criterion, a repeated name) is skipped and the report ends with `⚠️ Breakout setting ignored: …`; a breakout that cannot be computed keeps its heading with `⚠️ Not reported: …`. `dm-report --csv PATH` on its own does not load `credentials.json` and so shows no breakouts.

## CLI

Render the report body from the configured results directory:

```bash
python -m betfair_results_downloader dm-report
```

Render the report for a specific timestamp:

```bash
python -m betfair_results_downloader dm-report --at 2026-06-06T21:00:00+10:00
```

Render the report from a specific CSV and show the source path:

```bash
python -m betfair_results_downloader dm-report --csv /path/to/cleared_orders_cleaned.csv --show-source
```

If `--at` is provided without a timezone offset, it is interpreted as `Australia/Sydney` local time.

When `--csv` is not provided, `dm-report` prefers the exact canonical filename `cleared_orders_cleaned.csv` when present. If that file is absent, it falls back to the best discovered cleared-orders CSV in the results directory.

To backfill the commission store itself (e.g. after upgrading, or to fill a
gap) without touching bets or the canonical:

```bash
python -m betfair_results_downloader backfill-commission --from YYYY-MM-DD --to YYYY-MM-DD
```

## Example output

Every figure in these samples is invented.

The text is written for Slack, which renders `*bold*`. Each line leads
with net, the figure read first when Slack wraps the line on a phone. The
commission rate (commission as a percentage of gross) follows, or `n/a`
when gross is zero or a loss, or when any market in the line is commission
unknown. A weekday report:

```text
*Betfair results* · Saturday 6 June, 6:00 AM

*Today* (since 12:00 AM)
• *Total: net $45.24* (gross $48.90, commission $3.66 · 7.5%)
• Horses: net $33.49 (gross $36.40, commission $2.91 · 8.0%)
• Greyhounds: net $11.75 (gross $12.50, commission $0.75 · 6.0%)

*Yesterday* (Friday 5 June)
• *Total: net $112.62* (gross $121.80, commission $9.18 · 7.5%)
• Horses: net $89.52 (gross $97.30, commission $7.78 · 8.0%)
• Greyhounds: net $11.51 (gross $12.25, commission $0.74 · 6.0%)
• Tennis: net $11.59 (gross $12.25, commission $0.66 · 5.4%)

*Week to date* (since Sunday 12:00 AM)
• *Total: net $379.84* (gross $412.35, commission $32.51 · 7.9%)
• Horses: net $326.69 (gross $355.10, commission $28.41 · 8.0%)
• Greyhounds: net $53.81 (gross $57.25, commission $3.44 · 6.0%)
• Tennis: net $11.59 (gross $12.25, commission $0.66 · 5.4%)
• Soccer: net -$12.25 (gross -$12.25, commission $0.00 · n/a)

*Pending* (partially settled, not counted above)
• 2 markets, $17.40 settled so far — each counts in full on the day it closes
```

The Sunday report swaps Week to date for the finished week and adds the
month and year:

```text
*Betfair results* · Sunday 7 June, 7:35 PM

*Today* (since 12:00 AM)
• *Total: net $45.24* (gross $48.90, commission $3.66 · 7.5%)
• Horses: net $33.49 (gross $36.40, commission $2.91 · 8.0%)
• Greyhounds: net $11.75 (gross $12.50, commission $0.75 · 6.0%)

*Yesterday* (Saturday 6 June)
• *Total: net $112.62* (gross $121.80, commission $9.18 · 7.5%)
• Horses: net $89.52 (gross $97.30, commission $7.78 · 8.0%)
• Greyhounds: net $11.51 (gross $12.25, commission $0.74 · 6.0%)
• Tennis: net $11.59 (gross $12.25, commission $0.66 · 5.4%)

*Last week* (Sunday 31 May – Saturday 6 June)
• *Total: net $492.46* (gross $534.15, commission $41.69 · 7.8%)
• Horses: net $416.21 (gross $452.40, commission $36.19 · 8.0%)
• Greyhounds: net $65.32 (gross $69.50, commission $4.18 · 6.0%)
• Tennis: net $23.18 (gross $24.50, commission $1.32 · 5.4%)
• Soccer: net -$12.25 (gross -$12.25, commission $0.00 · n/a)

*Month to date* (since Monday 1 June)
• *Total: net $1,729.99* (gross $1,870.10, commission $140.11 · n/a)
• Horses: net $1,382.02 (gross $1,502.20, commission $120.18 · 8.0%)
• Greyhounds: net $291.54 (gross $310.15, commission $18.61 · 6.0%)
• Golf: net $33.25 (gross $33.25, commission $0.00 · n/a)
• Tennis: net $23.18 (gross $24.50, commission $1.32 · 5.4%)
• ⚠️ Commission unknown for 1 market (counted as $0.00)

*Year to date* (since Thursday 1 January)
• *Total: net $20,292.61* (gross $21,994.10, commission $1,701.49 · n/a)
• Horses: net $17,443.57 (gross $18,960.40, commission $1,516.83 · 8.0%)
• Greyhounds: net $2,736.06 (gross $2,910.70, commission $174.64 · 6.0%)
• Tennis: net $175.48 (gross $185.50, commission $10.02 · 5.4%)
• Soccer: net -$95.75 (gross -$95.75, commission $0.00 · n/a)
• Golf: net $33.25 (gross $33.25, commission $0.00 · n/a)
• ⚠️ Commission unknown for 1 market (counted as $0.00)

*Pending* (partially settled, not counted above)
• None
```

When posting, `--post-slack` escapes `&`, `<` and `>`, which Slack would
otherwise read as entities or as link and mention syntax. That keeps
exception text such as `<urlopen error ...>` visible in failure alerts.

## Recommended operational model

Use this command as the data/report-generation layer, then have your preferred agent or scheduler trigger it and send the returned text to the user. Nothing in the report depends on which one you use: it only needs to run `scripts/render_dm_report.sh` (or `dm-report`) and forward what is printed.

### Source of truth split

**Downloader cadence** should be owned by the operating-system scheduler, not by the messaging/reporting layer.

Current recommended downloader cadence on macOS launchd:

- `05:30` Australia/Sydney
- `09:00` Australia/Sydney
- `19:00` Australia/Sydney
- `23:00` Australia/Sydney

**Reporting cadence** should be owned by your delivery agent or scheduler:

- `06:00` Australia/Sydney
- `19:35` Australia/Sydney

Downloader scheduler semantics are now explicitly dual-tracked:

- trigger times fire in the Mac's system timezone, which should be the same zone as `schedule.timezone`
- all four scheduled runs perform timestamp-based incremental download attempts
- UTC coverage is still recorded alongside local coverage for auditability and interoperability
- the primary incremental checkpoint is the latest confirmed settled timestamp, with a default 2-hour overlap

That preserves a clean separation of concerns:

- downloader repo generates and refreshes data
- downloader repo renders the report body via `dm-report`
- your delivery agent handles user messaging and delivery timing

### Expected semantics

- The `06:00` report is primarily valuable for the *week-to-date* (*last week* on Sundays) and *yesterday* sections: it is the first full picture of the previous day.
- The `06:00` *today* section may legitimately be `$0.00` if nothing has settled since midnight Sydney time.
- The `06:00` *today* section may also legitimately show an outright market sitting in the Pending section instead of a total — Betfair settling early legs of a still-open tournament is expected, not a bug.
- The `19:35` report is expected to be the more meaningful day-level operational summary.

### Why this design is preferred

- avoids embedding Slack bot delivery into the downloader pipeline
- keeps chat transport concerns out of the data-processing runtime
- makes the report text deterministic and testable from the command line
- allows the downloader schedule and user-facing report schedule to evolve independently

## Validation

The implementation is covered by unit tests in:

- `tests/test_daily_dm_report.py`
- `tests/test_cli_dm_report.py`
- `tests/test_report_settlement_gating.py` — pending-market gating, close-date attribution, degrade-to-old-behaviour on a missing/unreadable status file
- `tests/test_market_status.py` — `market_status.py`: `listMarketBook` batching/absence handling, market selection, merge/prune of the status file
- `tests/test_runner_market_status.py` — the pipeline step's wiring into `run`/`backfill`, including its non-fatal failure handling

Those tests verify:

- Sunday-start week logic
- same-day totals
- the full-previous-day Yesterday window, including across the week boundary
- the Sunday-only Last week, Month to date and Year to date sections, and Last week's boundaries
- Slack formatting: title line, bold headings and Total, net-first lines, balanced `*` markers, and escaping of `&`, `<` and `>` when posting
- Sydney timezone handling
- all-sports coverage, ordered by absolute profit
- partially-settled markets held out of totals and summarised in the Pending section
- CLI rendering behavior
- exact canonical CSV preference when present

## Direct Slack delivery

`dm-report --post-slack` posts the rendered report to Slack directly, so a
plain launchd job can deliver it with no agent involved.

### Why this exists

Delivering via an agent turn cost roughly 43k tokens per run to execute one
fixed command and forward its stdout verbatim -- the cron payload itself said
"Do not add commentary -- just deliver the report text". No judgment was
required anywhere in it, and the agent added a failure mode of its own: on
2026-08-29 a run failed at Slack delivery rather than at the data.

This is a deliberate trade against the separation described above. The
judgment is that for a fixed command with no decisions in it, an LLM in the
delivery path costs more reliability than it buys.

### Configuration

Credentials are read from `~/.betfair/slack.json`, falling back to a `slack`
section in credentials.json:

```json
{
  "bot_token": "xoxb-...",
  "channel": "U0000000000",
  "enabled": true
}
```

`channel` may be a channel ID or a user ID; a user ID opens a DM. Create the
file with mode `600`.

The local file takes precedence deliberately. It lives on local disk rather
than in OneDrive, so failures are still announced when credentials.json is
itself the unreadable file -- the failure seen on 2026-08-30, when OneDrive
evicted it and the run died with
`OSError: [Errno 11] Resource deadlock avoided`.

### Failure reporting

With `--post-slack`, failures are posted as well as printed, so a broken run
is announced rather than failing silently into a log. This covers unreadable
or missing credentials, a missing `paths.results_csv_dir`, a malformed
`--at` value, and any error while building the report.

### Scheduling

```xml
<key>ProgramArguments</key>
<array>
  <string>/path/to/repo/.venv/bin/python</string>
  <string>-m</string>
  <string>betfair_results_downloader</string>
  <string>dm-report</string>
  <string>--post-slack</string>
</array>
```

Install as a LaunchAgent with the report times in `StartCalendarInterval`.
Run it after the downloader cadence so the report reflects a completed run.
