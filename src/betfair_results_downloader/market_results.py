"""
The market results feed: one row per finished market, net of commission.

This is the contract the Betfair dashboard ingests in place of the website
"Betting P&L" download. It is written to ``<results_csv_dir>/`` as two
files:

- ``market_results.csv`` -- one row per market, columns
  :data:`FEED_COLUMNS`. Settled times are given in UTC and, to match the
  website download the dashboard's history came from, as naive Sydney time.
- ``market_results.meta.json`` -- when the feed was built, when a run last
  downloaded from Betfair (``lastDownloadUtc``, which a rebuild from disk
  does not advance), a SHA-256 of the CSV, and what was held back. A reader checks the hash so it never
  pairs a new CSV with an old summary, and can skip a publish when the
  hash is unchanged.

The feed is cumulative. A market whose bets have moved out of the rolling
canonical into the yearly archives keeps the row it last had, carried
forward from the previous feed, so history never drops out of the file.

A market appears only when its figure is final. The feed uses the same
settlement and commission rules as the daily DM report, and is stricter
than it about status (see _hold_unchecked):

- A partially settled market (an outright still being settled leg by leg)
  is held back until Betfair closes it. It then appears once, for the whole
  market, at its close: the time of its last settled leg when no run saw
  the market still open after that leg, otherwise the moment the close was
  observed (see :func:`_settled_times`). The website download instead caught the interim
  legs in one week and the full market again in a later one, which
  double-counted it.
- A market whose commission is not yet known is held back until a later
  run reads it (see :func:`~.reporting.daily_dm_report.market_commission_frame`).
  Publishing its gross would overstate it, and publishing gross less zero
  would be a silent zero commission.

The meta records both counts, and the oldest commission-unknown market's
age, so the runner can warn when a market is stuck rather than late.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pandas as pd

from .commission import (
    DEFAULT_RECENT_DAYS,
    DEFAULT_REQUERY_LOOKBACK_DAYS,
    load_market_commission,
    resolve_commission_path,
)
from .config import EVENTTYPE_HORSES
from .csv_utils import decimal_key
from .downloader_core import resolve_enrichment_cache_dir
from .irish_courses import IRISH_TAG, course_list_disagreements, tag_irish_markets
from .market_names import (
    AUSTRALIAN_TAG,
    SOURCE_FALLBACK,
    UNKNOWN_COUNTRY,
    resolve_market_names,
)
from .market_status import (
    CANONICAL_FILENAME,
    DEFAULT_ABSENT_RECHECK_HOURS,
    RACING_EVENT_TYPE_IDS,
    SOURCE_ABSENT,
    _fmt_utc,
    _now_utc,
    is_pending_status,
    load_market_status,
    resolve_status_path,
)
from .racecard import load_racecard, resolve_racecard_path
from .reporting.daily_dm_report import (
    apply_settlement_status,
    market_commission_frame,
    supplement_with_archived_legs,
)
from .reporting.schema import SYDNEY_TZ, normalize_cleared_orders_schema
from .venue_tracks import load_venue_tracks, resolve_venue_tracks_path

logger = logging.getLogger(__name__)

FEED_FILENAME = "market_results.csv"
META_FILENAME = "market_results.meta.json"
# The last consistent generation, kept so an interrupted write can heal.
PREV_FEED_FILENAME = "market_results.prev.csv"
PREV_META_FILENAME = "market_results.prev.meta.json"

# Bumped whenever a column is added, removed or changes meaning; the
# dashboard refuses a version it does not know.
SCHEMA_VERSION = 1

FEED_COLUMNS: list[str] = [
    "marketId",
    "eventTypeId",
    "sport",
    # "Horse Racing / Morphettville (AUS) 14th Nov : R7 1200m Hcp"
    "market",
    # racecard | catalogue | item_description | fallback (see market_names)
    "nameSource",
    # The market's last settled leg; for a market still seen open by a run
    # after that leg, the moment the close was observed.
    "settledUtc",
    "settledLocal",
    "betCount",
    "grossProfit",
    "commission",
    "netProfit",
]

# The canonical's columns the feed needs. betId lets the archived legs of a
# long-running outright be merged without double counting.
_CANONICAL_COLUMNS = [
    "betId",
    "marketId",
    "eventTypeId",
    "settledDate",
    "profit",
    "evt_eventName",
    "mkt_marketName",
]

# A commission figure normally lands within a run or two of settlement. One
# still missing after this long is stuck, not late, and is worth a warning.
STUCK_COMMISSION_HOURS = 48

# The same patience for a market with no settlement-status row. Runs seed
# unrecorded markets (up to a cap per run), so two days without a row is
# worth saying, whether a fault or a long first catch-up.
STUCK_STATUS_HOURS = 48

# A market must have a settlement-status row before it is published, unless
# it is a racing market settled more than this many days ago. The report's
# rule that "no row means final" would otherwise publish an outright that
# is still open as finished. The status step records every market a run
# touches, seeds a fortnight of unrecorded ones, and seeds every unrecorded
# non-racing market of any age (market_status). So a missing row means that
# step failed or has not reached the market yet. Racing markets close
# within hours, so an old unrecorded race predates status tracking and is
# final.
STATUS_REQUIRED_DAYS = 14


# Betfair settles a market's bets and marks the market CLOSED a little
# apart: a race whose bets settled two minutes before a run can still be
# open to that run. A last leg settled this long before the market was
# last seen open is still taken as its settlement (see _settled_times).
SETTLEMENT_LAG = pd.Timedelta(hours=1)

# The longest gap between two scheduled runs (09:00 to 19:00), standing in
# for the last open sighting on status rows that predate lastPendingUtc.
LONGEST_RUN_GAP = pd.Timedelta(hours=10)


@dataclass
class FeedResult:
    feed: pd.DataFrame
    meta: dict[str, Any]
    message: str
    warnings: list[str] = field(default_factory=list)


def _market_keys(final: pd.DataFrame) -> list[str]:
    """
    The per-market key :func:`market_commission_frame` uses, row for row:
    the numeric marketId, or ``blank:<position>`` for a row without one so
    that each such row stands as its own commission-unknown market.
    """
    ids = final["marketId"].fillna("").astype(str).str.strip()
    return [
        decimal_key(mid) if mid else f"blank:{pos}"
        for pos, mid in enumerate(ids.tolist())
    ]


def _store_by_key(market_commission: pd.DataFrame | None) -> pd.DataFrame:
    """
    The commission store indexed by numeric key: its marketId spelling,
    Betfair's whole-market gross and its bet count.

    The spelling matters because the dashboard keys on the id: the store's
    ids come straight from the API as strings, while the canonical still
    holds float-damaged spellings for some historical rows ("1.20000033"
    for "1.200000330").

    The gross matters because it is Betfair's own figure for the market,
    and it is the one the website download agreed with to the cent. The
    canonical's per-bet sum can differ from it: a long-running outright's
    early bets can be older than the canonical's start, and a bet Betfair
    settled and later took back out of the market stays in the canonical
    under its own betId. Where the two differed on live data (a handful of
    markets) the store matched the website each time.
    """
    columns = ["storeMarketId", "storeGross", "storeBetCount"]
    if market_commission is None or market_commission.empty:
        return pd.DataFrame(columns=columns)
    store = market_commission.copy()
    store["storeMarketId"] = store["marketId"].fillna("").astype(str).str.strip()
    store = store[store["storeMarketId"] != ""]
    store["_key"] = store["storeMarketId"].map(decimal_key)
    store["storeGross"] = pd.to_numeric(store["grossProfit"], errors="coerce")
    store["storeBetCount"] = pd.to_numeric(store["betCount"], errors="coerce")
    store = store.drop_duplicates(subset=["_key"], keep="last")
    return store.set_index("_key")[columns]


def _hold_unchecked(
    final: pd.DataFrame,
    market_status: pd.DataFrame | None,
    now_utc: datetime,
) -> tuple[pd.DataFrame, int, int]:
    """
    Drop markets that must have a status row and don't.

    Returns ``(the rest, markets held, markets held that are stuck)``; a
    stuck market has had no status row for :data:`STUCK_STATUS_HOURS`.
    """
    if final.empty:
        return final, 0, 0
    recorded: set[str] = set()
    if market_status is not None and not market_status.empty:
        recorded = set(
            market_status["marketId"].fillna("").astype(str).map(decimal_key)
        )
    keys = final["marketId"].fillna("").astype(str).map(decimal_key)
    latest = final.groupby(keys)["settled_dt_utc"].transform("max")
    cutoff = pd.Timestamp(now_utc) - pd.Timedelta(days=STATUS_REQUIRED_DAYS)
    racing = (
        final["eventTypeId"]
        .fillna("")
        .astype(str)
        .str.strip()
        .isin(RACING_EVENT_TYPE_IDS)
    )
    from_archive = (
        final[ARCHIVED_COLUMN].fillna("").astype(str) == "1"
        if ARCHIVED_COLUMN in final.columns
        else pd.Series(False, index=final.index)
    )
    # Final without a status row only if genuinely old, whatever
    # user.canonical_archive_months is set to: a shorter window could
    # archive a still-open outright within months.
    archive_cutoff = pd.Timestamp(now_utc) - pd.Timedelta(days=ARCHIVE_FINAL_DAYS)
    archive_only = from_archive.groupby(keys).transform("all") & (
        latest < archive_cutoff
    )
    needs_row = (~racing | (latest >= cutoff)) & ~archive_only
    unchecked = (keys != "") & ~keys.isin(recorded) & needs_row
    provisional = keys.isin(_provisional_absent_keys(market_status, now_utc))
    # A non-racing market closed only by absence is not yet confirmed: one
    # dropped response row records an OPEN outright that way, and the next
    # runs re-check it (market_status DEFAULT_ABSENT_RECHECK_HOURS). Held if
    # it could plausibly still be open: seen pending before, or settled a
    # leg recently. A long-finished market absent from the book on its
    # first check is closed in fact, and is published.
    was_pending = keys.isin(_ever_pending_keys(market_status))
    unconfirmed = (
        provisional & ~racing & (was_pending | (latest >= cutoff)) & ~archive_only
    )
    held = unchecked | unconfirmed
    # A market with no status row two days after its last leg is not merely
    # waiting for the next run: runs seed unrecorded markets, so several
    # have passed without recording it. Two kinds are left out because the
    # seed never reaches them and the warning could not be cleared: an
    # archive-only market (the seed does not read the archives; it waits
    # by design until old enough to be final) and a market with no event
    # type (the any-age seed skips those).
    stuck_cutoff = pd.Timestamp(now_utc) - pd.Timedelta(hours=STUCK_STATUS_HOURS)
    all_archived = from_archive.groupby(keys).transform("all")
    has_event_type = final["eventTypeId"].fillna("").astype(str).str.strip() != ""
    stuck = unchecked & ~all_archived & has_event_type & (latest < stuck_cutoff)
    return final.loc[~held], int(keys[held].nunique()), int(keys[stuck].nunique())


def _ever_pending_keys(market_status: pd.DataFrame | None) -> set[str]:
    if market_status is None or market_status.empty:
        return set()
    first = market_status["firstPendingUtc"].fillna("").astype(str)
    ids = market_status.loc[first != "", "marketId"].fillna("").astype(str)
    return set(ids.map(decimal_key))


def _provisional_absent_keys(
    market_status: pd.DataFrame | None, now_utc: datetime
) -> set[str]:
    """Markets recorded CLOSED by absence within the re-check window."""
    if market_status is None or market_status.empty:
        return set()
    closed_at = pd.to_datetime(
        market_status["closedObservedUtc"], utc=True, errors="coerce", format="ISO8601"
    )
    window = pd.Timestamp(now_utc) - pd.Timedelta(hours=DEFAULT_ABSENT_RECHECK_HOURS)
    mask = (
        (market_status["source"].astype(str) == SOURCE_ABSENT)
        & (market_status["status"].astype(str).str.upper() == "CLOSED")
        & closed_at.notna()
        & (closed_at >= window)
    )
    return set(
        market_status.loc[mask, "marketId"].fillna("").astype(str).map(decimal_key)
    )


def _carry_forward(
    feed: pd.DataFrame,
    previous_feed: pd.DataFrame | None,
    canonical_keys: set[str],
) -> tuple[pd.DataFrame, int]:
    """Append the previous feed's rows for markets no longer in the canonical."""
    if previous_feed is None or previous_feed.empty:
        return feed, 0
    prev = previous_feed.reindex(columns=FEED_COLUMNS).copy()
    keys = prev["marketId"].fillna("").astype(str).map(decimal_key)
    keep = prev.loc[(keys != "") & ~keys.isin(canonical_keys)].copy()
    if keep.empty:
        return feed, 0
    for col in ("grossProfit", "commission", "netProfit"):
        keep[col] = pd.to_numeric(keep[col], errors="raise").round(2)
    keep["betCount"] = pd.to_numeric(keep["betCount"], errors="raise").astype(int)
    merged = pd.concat([keep, feed], ignore_index=True) if len(feed) else keep
    merged = merged.sort_values(["settledUtc", "marketId"]).reset_index(drop=True)
    return merged.reindex(columns=FEED_COLUMNS), len(keep)


def _read_consistent_pair(
    feed_path: Path, meta_path: Path
) -> tuple[bytes, dict] | None:
    """The pair's bytes and meta when both exist, parse and agree; else None."""
    if not feed_path.exists() or not meta_path.exists():
        return None
    try:
        payload = feed_path.read_bytes()
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if hashlib.sha256(payload).hexdigest() != meta.get("csvSha256"):
        return None
    return payload, meta


def load_previous_feed(results_dir: Path) -> pd.DataFrame | None:
    """
    The feed last written, for carrying aged-out markets forward.

    ``None`` when no feed has been written yet. If the current pair does not
    agree (a run died between its two replacements), the previous
    generation that :func:`write_market_results` keeps is used instead, so
    an interrupted write heals on the next run. Raises when neither pair is
    usable, or the feed is of another schema: rebuilding without it would
    silently drop every market that has aged out of the canonical.
    """
    results_dir = Path(results_dir)
    current = (results_dir / FEED_FILENAME, results_dir / META_FILENAME)
    previous = (results_dir / PREV_FEED_FILENAME, results_dir / PREV_META_FILENAME)
    if not any(path.exists() for path in (*current, *previous)):
        return None
    pair = _read_consistent_pair(*current)
    if pair is None:
        pair = _read_consistent_pair(*previous)
        if pair is None:
            raise ValueError(
                "Previous feed does not match its meta and no consistent earlier "
                "generation is kept; not carrying it forward."
            )
        logger.warning(
            "Results feed and its meta disagree (an interrupted write); "
            "rebuilding from the previous generation."
        )
    payload, meta = pair
    if meta.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(
            f"Previous feed is schema {meta.get('schemaVersion')!r}, expected "
            f"{SCHEMA_VERSION}; not carrying it forward."
        )
    return pd.read_csv(BytesIO(payload), dtype=str, keep_default_na=False)


def _settled_times(per_market: pd.DataFrame, market_status: pd.DataFrame | None):
    """
    When each market settled, for the feed's ``settledUtc``/``settledLocal``.

    ``last_settled_local`` (from the commission frame) is already right for
    a market closed at first sight: its last leg. For a market that was seen
    partially settled and later closed it is the moment a run *observed* the
    close. That is the best date for an outright whose last leg for this
    account settled long before the market closed: it appears at its close,
    not back in a week long since published. But it is a run time, up to
    ten hours after the fact, and most markets ever seen open are not
    outrights: on a live store more than half were ordinary markets a run
    happened to catch between the bets settling and Betfair marking the
    market CLOSED, some of them pushed onto the next day.

    The status file brackets the real close between the last run that saw
    the market open and the first that saw it closed. If the last leg
    settled after that last open sighting, or at most
    :data:`SETTLEMENT_LAG` before it, nothing shows the market staying open
    after the leg, and the leg is taken as the settlement. A leg older than
    that was followed by a run that still saw the market open, so it was an
    interim leg, and the observed close stands.

    Accepted: an outright's interim leg that settles within the lag before
    a run, with the market closing before the next run, is dated at that
    leg, at most one run interval before the true close.
    """
    settled = per_market["last_settled_local"].copy()
    if market_status is None or market_status.empty or per_market.empty:
        return settled
    brackets = _close_brackets(market_status)
    for idx, key, last_leg in zip(
        per_market.index, per_market["_key"], per_market["lastLegUtc"], strict=True
    ):
        bracket = brackets.get(key)
        if bracket is None or pd.isna(last_leg):
            continue
        last_seen_open, observed_close = bracket
        if last_seen_open - SETTLEMENT_LAG <= last_leg <= observed_close:
            settled.at[idx] = last_leg.tz_convert(SYDNEY_TZ)
    return settled


def _close_brackets(
    market_status: pd.DataFrame,
) -> dict[str, tuple[pd.Timestamp, pd.Timestamp]]:
    """
    ``key -> (last seen open, close first observed)`` for every market that
    was seen partially settled and has since been observed CLOSED: the same
    markets :func:`~.reporting.daily_dm_report.apply_settlement_status`
    re-dates to the observed close.

    A row last seen open before ``lastPendingUtc`` was recorded has no such
    time. The run before the one that observed the close must have seen the
    market open, so the open sighting is taken as one run interval
    (:data:`LONGEST_RUN_GAP`) before the observed close. That is this
    deployment's cadence, not a fact about every schedule: where runs were
    further apart, the true sighting was earlier, a real closing leg can
    fall outside the stand-in bracket, and the market keeps the observed
    close it had before this rule existed. The stand-in can only fail in
    that direction, never by dating a market at an interim leg, and it
    applies only to rows closed before the column was recorded.
    """

    def column(name: str) -> pd.Series:
        if name not in market_status.columns:
            return pd.Series(
                pd.NaT, index=market_status.index, dtype="datetime64[ns, UTC]"
            )
        return pd.to_datetime(
            market_status[name], utc=True, errors="coerce", format="ISO8601"
        )

    keys = market_status["marketId"].fillna("").astype(str).map(decimal_key)
    closed = ~market_status["status"].map(is_pending_status)
    first_pending, last_pending, observed = (
        column("firstPendingUtc"),
        column("lastPendingUtc"),
        column("closedObservedUtc"),
    )
    out: dict[str, tuple[pd.Timestamp, pd.Timestamp]] = {}
    for key, is_closed, first, last, close in zip(
        keys, closed, first_pending, last_pending, observed, strict=True
    ):
        if not key or not is_closed or pd.isna(first) or pd.isna(close):
            continue
        out[key] = (last if pd.notna(last) else close - LONGEST_RUN_GAP, close)
    return out


# The commission check on start-time countries (see _rate_check) reads a
# market's rate as commission over gross, which rounding to the cent makes
# unreliable on a small win.
RATE_CHECK_MIN_GROSS = 5.0
# Fewer reference markets than this and the usual range of rates is not
# known well enough to judge anything against.
RATE_CHECK_MIN_REFERENCE = 50
# Disagreements are reported once they pass both of these: a couple of odd
# markets are not a rule gone wrong.
RATE_CHECK_ALERT_COUNT = 3
RATE_CHECK_ALERT_SHARE = 0.02
# Only recent markets are checked. The rates an account is charged change
# over the years, and a disagreement from long ago would otherwise repeat
# its warning on every run for as long as the market stays in the feed.
RATE_CHECK_DAYS = 60


def _is_horse_racing(event_type_id: Any) -> bool:
    try:
        return int(float(event_type_id)) == EVENTTYPE_HORSES
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class RateCheck:
    """How the start-time countries fared against the commission charged."""

    # Markets whose country came from the start-time rule.
    timed: int = 0
    # Of those, winners large enough to read a rate from.
    checked: int = 0
    # Of those, markets charged at a rate the named country does not use.
    disagreed: int = 0

    @property
    def alarming(self) -> bool:
        return (
            self.disagreed > RATE_CHECK_ALERT_COUNT
            and self.disagreed > RATE_CHECK_ALERT_SHARE * self.checked
        )


def _rate_check(ready: pd.DataFrame, now_utc: datetime) -> RateCheck:
    """
    Check the start-time rule against the commission Betfair charged.

    Betfair charges Australian racing at different rates from everything
    else, so a winning market's rate says which side of that line it is on.
    The rate cannot name the country itself: only winners have one, and a
    country given to winners alone would skew every per-country profit
    figure. It can audit the rule that does. The usual range of rates for
    racing outside Australia is taken from this feed's own markets whose
    country was never in doubt, so the check follows the account's rates
    as they change. A market the rule called Australian inside that range,
    or UK outside it, is a disagreement. Only horse racing settled in the
    last ``RATE_CHECK_DAYS`` days takes part, on both sides: the rule only
    decides horse racing, and greyhounds need not be charged alike.
    """
    settled = pd.to_datetime(ready["settled_dt_local"], utc=True)
    recent = settled >= pd.Timestamp(now_utc) - pd.Timedelta(days=RATE_CHECK_DAYS)
    horses = ready["eventTypeId"].map(_is_horse_racing)
    ready = ready.loc[recent & horses]
    timed = ready["countryByStartTime"].astype(bool)
    if not timed.any():
        return RateCheck()
    gross = ready["grossProfit"].astype(float)
    readable = gross >= RATE_CHECK_MIN_GROSS
    rate = ready["commission"].astype(float) / gross.where(readable)
    names = ready["market"].astype(str)
    australian = names.str.contains(f" {AUSTRALIAN_TAG} ", regex=False)
    known_elsewhere = (
        readable
        & ~timed
        & ~australian
        & ~names.str.contains(f"({UNKNOWN_COUNTRY})", regex=False)
    )
    checked = timed & readable
    if known_elsewhere.sum() < RATE_CHECK_MIN_REFERENCE:
        return RateCheck(timed=int(timed.sum()))
    low, high = rate[known_elsewhere].quantile([0.005, 0.995])
    in_range = (rate >= low) & (rate <= high)
    disagreed = checked & (australian == in_range)
    return RateCheck(
        timed=int(timed.sum()),
        checked=int(checked.sum()),
        disagreed=int(disagreed.sum()),
    )


def _first_present(series: pd.Series) -> Any:
    present = series.dropna()
    present = present[present.astype(str).str.strip() != ""]
    return present.iloc[0] if not present.empty else None


def _finish_ready_markets(
    ready: pd.DataFrame,
    market_commission: pd.DataFrame | None,
    *,
    racecard: pd.DataFrame | None,
    catalogue: pd.DataFrame | None,
    venue_store: pd.DataFrame | None = None,
    now_utc: datetime,
) -> tuple[pd.DataFrame, int, RateCheck]:
    """
    Turn the markets whose figure is final into feed rows.

    Returns ``(feed, markets whose canonical sum differed from Betfair's
    gross, the commission check on start-time countries)``. An empty input
    is an empty feed with the full column set, so a run that holds every
    market back still writes a well-formed file.
    """
    if ready.empty:
        return pd.DataFrame(columns=FEED_COLUMNS), 0, RateCheck()
    # A market whose commission is known has a store row by construction;
    # its gross and bet count come from there (see _store_by_key).
    ready = ready.join(_store_by_key(market_commission), on="_key")
    canonical_gross = ready["grossProfit"].astype(float).round(2)
    has_store = ready["storeGross"].notna()
    gross_mismatch = has_store & (
        (ready["storeGross"].round(2) - canonical_gross).abs() > 0.005
    )
    ready.loc[has_store, "marketId"] = ready.loc[has_store, "storeMarketId"]
    ready.loc[has_store, "grossProfit"] = ready.loc[has_store, "storeGross"]
    with_count = has_store & ready["storeBetCount"].notna()
    ready.loc[with_count, "betCount"] = ready.loc[with_count, "storeBetCount"]
    ready["betCount"] = ready["betCount"].astype(int)
    ready = resolve_market_names(
        ready, racecard=racecard, catalogue=catalogue, venue_store=venue_store
    )

    settled_local = pd.to_datetime(ready["settled_dt_local"]).dt.tz_convert(SYDNEY_TZ)
    ready["settledUtc"] = settled_local.dt.tz_convert("UTC").map(_fmt_utc)
    ready["settledLocal"] = settled_local.dt.strftime("%Y-%m-%d %H:%M:%S")
    ready["grossProfit"] = ready["grossProfit"].astype(float).round(2)
    ready["commission"] = ready["commission"].astype(float).round(2)
    ready["netProfit"] = (ready["grossProfit"] - ready["commission"]).round(2)
    rate_check = _rate_check(ready, now_utc)
    feed = (
        ready.sort_values(["settledUtc", "marketId"])
        .reindex(columns=FEED_COLUMNS)
        .reset_index(drop=True)
    )
    return feed, int(gross_mismatch.sum()), rate_check


def build_market_results(
    df_raw: pd.DataFrame,
    *,
    market_status: pd.DataFrame | None,
    market_commission: pd.DataFrame | None,
    racecard: pd.DataFrame | None,
    catalogue: pd.DataFrame | None,
    previous_feed: pd.DataFrame | None = None,
    now: datetime | None = None,
    venue_store: pd.DataFrame | None = None,
) -> FeedResult:
    """
    Build the feed and its meta from frames already in memory.

    ``previous_feed`` is the last feed written (strings, as read from disk).
    Its rows for markets the canonical no longer holds at all -- their bets
    have moved to the yearly archives -- are carried forward unchanged, so
    the feed is cumulative without re-reading the archives on every run. A
    market still in the canonical is always rebuilt from it, so a carried
    row can never shadow a newer figure.
    """
    now_utc = _now_utc(now)
    normalized = normalize_cleared_orders_schema(df_raw)
    canonical_keys = set(normalized["marketId"].fillna("").astype(str).map(decimal_key))
    settled = normalized.dropna(subset=["settled_dt_local"]).copy()
    data_through = settled["settled_dt_utc"].max() if not settled.empty else None

    final, pending_rows = apply_settlement_status(settled, market_status)
    final, unchecked_markets, stuck_unchecked = _hold_unchecked(
        final, market_status, now_utc
    )
    final = final.reset_index(drop=True)
    commission = market_commission_frame(final, market_commission, market_status)

    final["_key"] = _market_keys(final)
    per_market = (
        final.groupby("_key", sort=False)
        .agg(
            marketId=("marketId", _first_present),
            eventTypeId=("eventTypeId", _first_present),
            evt_eventName=("evt_eventName", _first_present),
            mkt_marketName=("mkt_marketName", _first_present),
            grossProfit=("profit", "sum"),
            betCount=("profit", "size"),
            lastLegUtc=("settled_dt_utc", "max"),
        )
        .reset_index()
        # Keys are strings on both sides; an empty frame would otherwise
        # infer a numeric dtype and refuse the merge.
        .astype({"_key": str})
        .merge(commission.astype({"_key": str}), on="_key", how="left")
    )
    per_market["settled_dt_local"] = _settled_times(per_market, market_status)

    blank_id = per_market["_key"].astype(str).str.startswith("blank:")
    unknown = per_market["unknown"].fillna(True).astype(bool)
    held = per_market.loc[unknown]
    ready = per_market.loc[~unknown].copy()

    feed, gross_mismatch_markets, rate_check = _finish_ready_markets(
        ready,
        market_commission,
        racecard=racecard,
        catalogue=catalogue,
        venue_store=venue_store,
        now_utc=now_utc,
    )
    feed, carried = _carry_forward(feed, previous_feed, canonical_keys)
    # After the carry-forward, so a row carried from a feed written before
    # Irish meetings were tagged gets the tag too.
    feed["market"] = tag_irish_markets(feed["market"])
    irish_audit = course_list_disagreements(racecard)

    # Stuck commission: rows with no marketId can never be read, so they are
    # counted separately rather than alerting on every run forever.
    held_with_id = held.loc[~held["_key"].astype(str).str.startswith("blank:")]
    # Betfair serves grouped (commission) rows for about a year, so a market
    # older than that -- an archive or an old backfill -- can never learn
    # its commission. It is counted, not alerted on every run.
    reach = pd.Timestamp(now_utc) - pd.Timedelta(days=DEFAULT_REQUERY_LOOKBACK_DAYS)
    unreachable = pd.to_datetime(held_with_id["last_settled_local"], utc=True) < reach
    unreachable_markets = int(unreachable.sum())
    held_with_id = held_with_id.loc[~unreachable]
    oldest_unknown_hours: float | None = None
    if not held_with_id.empty:
        oldest = pd.to_datetime(held_with_id["last_settled_local"]).min()
        oldest_unknown_hours = round(
            (now_utc - oldest.tz_convert("UTC").to_pydatetime()).total_seconds()
            / 3600.0,
            1,
        )
    pending_markets = (
        int(pending_rows["marketId"].map(decimal_key).nunique())
        if not pending_rows.empty
        else 0
    )
    fallback = feed["nameSource"] == SOURCE_FALLBACK
    unknown_country = fallback & feed["market"].astype(str).str.contains(
        f"({UNKNOWN_COUNTRY})", regex=False
    )
    meta: dict[str, Any] = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedUtc": _fmt_utc(now_utc),
        "dataThroughUtc": _fmt_utc(data_through.to_pydatetime())
        if data_through is not None and pd.notna(data_through)
        else None,
        "markets": len(feed),
        "settledFromLocal": feed["settledLocal"].min() if len(feed) else None,
        "settledToLocal": feed["settledLocal"].max() if len(feed) else None,
        "heldPendingMarkets": pending_markets,
        # No status row yet, or closed only by absence and not yet confirmed.
        "heldStatusUncheckedMarkets": unchecked_markets,
        # Markets aged out of the canonical, kept from the previous feed.
        "carriedForwardMarkets": carried,
        "heldCommissionUnknownMarkets": len(held_with_id),
        "oldestCommissionUnknownHours": oldest_unknown_hours,
        "heldNoMarketIdRows": int(blank_id.sum()),
        "heldCommissionUnreachableMarkets": unreachable_markets,
        "nameSources": {
            k: int(v) for k, v in feed["nameSource"].value_counts().items()
        },
        "unknownCountryMarkets": int(unknown_country.sum()),
        # Horse racing markets tagged as Irish (see irish_courses).
        "irishMarkets": int(
            feed["market"].astype(str).str.contains(f" {IRISH_TAG} ", regex=False).sum()
        ),
        # Markets whose canonical per-bet sum differs from Betfair's
        # whole-market gross, which the feed uses. Diagnostic only.
        "canonicalGrossMismatchMarkets": gross_mismatch_markets,
    }

    warnings: list[str] = []
    if (
        oldest_unknown_hours is not None
        and oldest_unknown_hours > STUCK_COMMISSION_HOURS
    ):
        warnings.append(
            f"⚠️ Results feed: {len(held_with_id):,} market(s) held back for "
            f"unknown commission, the oldest settled {oldest_unknown_hours:.0f}h "
            f"ago; they stay off the dashboard until a run reads their commission. "
            f"Scheduled runs retry markets settled in the last "
            f"{DEFAULT_RECENT_DAYS} days and any seen pending; for others run "
            f"'betfair-results backfill-commission --from YYYY-MM-DD --to "
            f"YYYY-MM-DD' over the days they settled."
        )
    if stuck_unchecked:
        warnings.append(
            f"⚠️ Results feed: {stuck_unchecked:,} market(s) held back with no "
            f"settlement status more than {STUCK_STATUS_HOURS}h after their "
            f"last bet settled; no run has recorded a status for them. A "
            f"first run on a long history catches up over several runs; "
            f"otherwise see the 'Market status' lines in the scheduler log."
        )
    if rate_check.alarming:
        warnings.append(
            f"⚠️ Results feed: {rate_check.disagreed:,} of {rate_check.checked:,} "
            f"recent markets given a country by start time were charged commission at "
            f"the other country's rate; the start-time rule may no longer hold."
        )
    irish_warning = irish_audit.warning()
    if irish_warning:
        warnings.append(irish_warning)
    irish_note = irish_audit.note()
    if irish_note:
        logger.info(irish_note)
    logger.info(
        "Results feed: %d horse racing market(s) in the last %d days given a "
        "country by start time; commission rate disagreed on %d of %d checked; "
        "%d racing market(s) in all with country unknown.",
        rate_check.timed,
        RATE_CHECK_DAYS,
        rate_check.disagreed,
        rate_check.checked,
        int(unknown_country.sum()),
    )
    message = (
        f"Results feed: {len(feed):,} markets; held back "
        f"{pending_markets:,} partially settled, {unchecked_markets:,} with no "
        f"settlement status yet and {len(held_with_id):,} commission-unknown; "
        f"names {meta['nameSources']}."
    )
    return FeedResult(feed=feed, meta=meta, message=message, warnings=warnings)


def _load_canonical(results_dir: Path) -> pd.DataFrame:
    path = Path(results_dir) / CANONICAL_FILENAME
    if not path.exists():
        raise FileNotFoundError(f"No canonical at {path}")
    return pd.read_csv(
        path,
        dtype=str,
        keep_default_na=False,
        usecols=lambda c: c in _CANONICAL_COLUMNS,
    )


def _load_catalogue_cache(cache_dir: Path) -> pd.DataFrame | None:
    """The enrichment step's catalogue cache; ``None`` when absent or damaged."""
    path = Path(cache_dir) / "market_catalogue_event_cache.csv"
    if not path.exists():
        return None
    try:
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    except (OSError, ValueError) as exc:
        logger.warning(
            "Could not read %s (%s: %s); racing names fall back without it.",
            path.name,
            type(exc).__name__,
            exc,
        )
        return None


ARCHIVE_GLOB = "cleared_orders_archive_*.csv.gz"

# Marks rows read from the yearly archives for a market the feed never had.
# Once its latest leg is ARCHIVE_FINAL_DAYS old it is final whether or not a
# status row survives (CLOSED rows are pruned after 400 days, and history
# from before status tracking never had one). With the default 12-month
# archive window every archived market is that old. With a shorter window
# a younger one waits in heldStatusUncheckedMarkets until it is a year old,
# because the status seed does not read the archives.
ARCHIVED_COLUMN = "_fromArchive"

# An archive-only market counts as final without a status row only when its
# latest leg is at least this old (see _hold_unchecked).
ARCHIVE_FINAL_DAYS = 365


def archive_signature(results_dir: Path) -> list[list[Any]]:
    """Name, size and modification time of every yearly archive, sorted."""
    return [
        [path.name, path.stat().st_size, path.stat().st_mtime_ns]
        for path in sorted(Path(results_dir).glob(ARCHIVE_GLOB))
    ]


def _previous_archive_signature(results_dir: Path) -> list[list[Any]] | None:
    """The archive signature the last feed was built with; None if unknown."""
    for name in (META_FILENAME, PREV_META_FILENAME):
        path = Path(results_dir) / name
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if "archiveSignature" in meta:
            return meta["archiveSignature"]
    return None


def _load_archives(results_dir: Path) -> pd.DataFrame:
    """
    Every archived bet, the columns the feed needs only.

    Raises on an unreadable archive: the new signature is recorded once the
    feed is written, so a skipped archive would never be read again.
    """
    frames = [
        pd.read_csv(
            path,
            dtype=str,
            keep_default_na=False,
            usecols=lambda c: c in _CANONICAL_COLUMNS,
        )
        for path in sorted(Path(results_dir).glob(ARCHIVE_GLOB))
    ]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def build_market_results_from_disk(
    results_dir: Path, *, now: datetime | None = None
) -> FeedResult:
    """
    Build the feed from the files a run leaves in ``results_dir``.

    The previous feed is read to carry forward markets that have aged out
    of the canonical; a damaged one raises rather than drop them. An
    unreadable status or commission file raises: without the status a
    pending outright would be published as final, and without commission
    every market would be held back. The previous feed then stays in place
    and ages, which the dashboard notices. A damaged racecard only costs
    names, so it is read leniently and reported.
    """
    results_dir = Path(results_dir)
    cache_dir = resolve_enrichment_cache_dir(results_dir)
    market_status = load_market_status(resolve_status_path(cache_dir))
    market_commission = load_market_commission(resolve_commission_path(cache_dir))
    warnings: list[str] = []
    try:
        racecard = load_racecard(resolve_racecard_path(cache_dir))
    except (OSError, ValueError) as exc:
        racecard = None
        warnings.append(
            f"⚠️ Results feed: racecard unreadable ({type(exc).__name__}: {exc}); "
            f"racing markets were named from the fallback."
        )
    try:
        venue_store = load_venue_tracks(resolve_venue_tracks_path(cache_dir))
    except (OSError, ValueError) as exc:
        venue_store = None
        warnings.append(
            f"⚠️ Results feed: venue store unreadable ({type(exc).__name__}: "
            f"{exc}); racing countries came from the current racecard only."
        )
    df_raw = _load_canonical(results_dir)
    df_raw = supplement_with_archived_legs(df_raw, market_status, results_dir)
    previous_feed = load_previous_feed(results_dir)
    # Archived markets reach the feed once, when the archives change: the
    # yearly roll moves bets out of the canonical, and a backfill of old
    # dates writes ordinary markets straight into an archive, so neither
    # would otherwise ever have a feed row to carry forward. Only markets
    # the feed has never had are added. A market already in it keeps its
    # carried row, which was built while its bets and status were current.
    # Unchanged archives are not read again.
    signature = archive_signature(results_dir)
    previous_signature = _previous_archive_signature(results_dir)
    newly_archived = pd.DataFrame()
    if signature and signature != previous_signature:
        from .downloader_core import _rows_not_already_held

        archived = _load_archives(results_dir)
        if not archived.empty:
            known = set(df_raw["marketId"].fillna("").astype(str).map(decimal_key))
            if previous_feed is not None and not previous_feed.empty:
                known |= set(previous_feed["marketId"].astype(str).map(decimal_key))
            keys = archived["marketId"].fillna("").astype(str).map(decimal_key)
            new_markets = archived.loc[(keys != "") & ~keys.isin(known)]
            extra = _rows_not_already_held(df_raw, new_markets).assign(
                **{ARCHIVED_COLUMN: "1"}
            )
            if len(extra):
                df_raw = pd.concat([df_raw, extra], ignore_index=True)
                newly_archived = extra
            logger.info(
                "Results feed: read the yearly archives; %d new archived market(s).",
                extra["marketId"].nunique() if len(extra) else 0,
            )
    result = build_market_results(
        df_raw,
        market_status=market_status,
        market_commission=market_commission,
        racecard=racecard,
        catalogue=_load_catalogue_cache(cache_dir),
        previous_feed=previous_feed,
        now=now,
        venue_store=venue_store,
    )
    # Recording the new signature is what stops the archives being read
    # again, so it is recorded only when every archived market that could
    # still reach the feed has done so. One held back this run (commission
    # not yet read, status not yet checked) has no feed row to carry
    # forward; with the signature recorded it would never be looked at
    # again.
    waiting = _archived_markets_still_waiting(newly_archived, result.feed, now)
    if waiting:
        logger.info(
            "Results feed: %d archived market(s) held back; the archives "
            "will be read again on the next build.",
            waiting,
        )
    result.meta["archiveSignature"] = previous_signature if waiting else signature
    result.warnings[:0] = warnings
    return result


def _archived_markets_still_waiting(
    newly_archived: pd.DataFrame, feed: pd.DataFrame, now: datetime | None
) -> int:
    """
    How many archived markets read this build are not in the feed yet but
    still could be.

    A market settled longer ago than Betfair serves commission for can
    never leave the held state, so it is not counted: waiting for it would
    re-read the archives on every build for good.
    """
    if newly_archived.empty:
        return 0
    settled = pd.to_datetime(newly_archived["settledDate"], utc=True, errors="coerce")
    latest_leg = settled.groupby(newly_archived["marketId"].map(decimal_key)).max()
    reach = pd.Timestamp(_now_utc(now)) - pd.Timedelta(
        days=DEFAULT_REQUERY_LOOKBACK_DAYS
    )
    reachable = set(latest_leg.index[latest_leg >= reach])
    in_feed = set(feed["marketId"].astype(str).map(decimal_key))
    return len(reachable - in_feed)


def _replace_atomically(path: Path, payload: bytes) -> None:
    # Writers are serialised by the pipeline lock (run_lock). The pid in the
    # name and the reader's hash check are the second line of defence where
    # that lock is unavailable: no shared temp file, no mismatched pair read.
    tmp_path = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp_path.write_bytes(payload)
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


def _previous_last_download(results_dir: Path) -> str | None:
    """
    When the feed on disk says a run last downloaded from Betfair; ``None``
    when it does not say.

    A meta written before ``lastDownloadUtc`` existed does not say: its
    ``generatedUtc`` was advanced by ``export-market-results`` as well as by
    runs, so a feed rebuilt by hand on a stopped installation would pass it
    off as a download. Unknown stays unknown until a run stamps it.
    """
    for name in (META_FILENAME, PREV_META_FILENAME):
        try:
            meta = json.loads((Path(results_dir) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(meta, dict) and "lastDownloadUtc" in meta:
            return meta["lastDownloadUtc"]
    return None


def write_market_results(
    results_dir: Path,
    result: FeedResult,
    *,
    downloaded_at: datetime | None = None,
) -> Path:
    """
    Write the CSV, then the meta that names its hash.

    ``downloaded_at`` is given by a run, which has just read Betfair, and
    becomes the meta's ``lastDownloadUtc``. A rebuild from disk
    (``export-market-results``) leaves it out and the previous value is
    carried forward: ``generatedUtc`` moves on every write, so a reader
    that judged freshness by it would take a rebuilt feed for proof that
    the downloader is still running. ``lastDownloadUtc`` is ``null`` when
    no run has stamped a feed here yet, which includes a rebuild of a feed
    written before the field existed.

    Each file is replaced atomically. A reader that lands between the two
    replacements sees a hash mismatch and waits for the next run, rather
    than publishing a new CSV against an old summary.

    Before replacing them, a consistent current pair is copied to
    ``market_results.prev.*``. If the process dies between the two
    replacements, the next run rebuilds from that generation (see
    :func:`load_previous_feed`) and rewrites both, so the mismatch heals.
    """
    results_dir = Path(results_dir)
    results_dir.mkdir(parents=True, exist_ok=True)
    feed_path = results_dir / FEED_FILENAME
    meta_path = results_dir / META_FILENAME
    current = _read_consistent_pair(feed_path, meta_path)
    if current is not None:
        payload, meta_now = current
        _replace_atomically(results_dir / PREV_FEED_FILENAME, payload)
        _replace_atomically(
            results_dir / PREV_META_FILENAME,
            (json.dumps(meta_now, indent=2, sort_keys=True) + "\n").encode("utf-8"),
        )
    last_download = (
        _fmt_utc(_now_utc(downloaded_at))
        if downloaded_at is not None
        else _previous_last_download(results_dir)
    )
    csv_bytes = result.feed.to_csv(index=False).encode("utf-8")
    meta = dict(
        result.meta,
        csvSha256=hashlib.sha256(csv_bytes).hexdigest(),
        lastDownloadUtc=last_download,
    )
    _replace_atomically(feed_path, csv_bytes)
    _replace_atomically(
        meta_path,
        (json.dumps(meta, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )
    return feed_path
