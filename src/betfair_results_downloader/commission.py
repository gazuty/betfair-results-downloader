"""
Per-market commission: what Betfair actually charged on each market.

The per-bet rows the downloader stores carry no commission at all -- Betfair
charges it per market, on the net winnings of the whole market, so there is
no per-bet figure to store. ``listClearedOrders`` with ``groupBy=MARKET``
returns one row per market with ``profit`` (gross: it equals the sum of the
per-bet profits exactly) and ``commission`` (the whole-market charge, 0.0 on
a losing market). Net for a market is gross minus commission. Three facts
about that endpoint, verified live on 2026-09-13, shape everything here:

- The grouped row sits at the market's *latest* settled leg: a window that
  covers only earlier legs returns nothing for the market. So a run window
  that contains a market's latest leg sees the whole market, and a market
  whose legs keep settling reappears in later windows with larger totals.
  The store therefore upserts by market and the latest read wins.
- A partially settled market reports commission 0.0 with a cumulative gross
  until it closes. A 0.0 read before the close is not the answer, only a
  placeholder, so every market that was ever seen pending (see
  :mod:`market_status`) is asked about again, by explicit id, until a read
  has been taken after the observed close.
- Grouped rows are available for about a year back, the same depth as the
  per-bet rows, so the whole canonical can be backfilled.

Commission rates vary by market and are not recoverable once the market has
left the catalogue; the store keeps the amount charged and the report
derives the effective percentage at the period and sport level, never per
market.

Observations live in ``<results_csv_dir>/.cache/market_commission.csv``
keyed by marketId (see :data:`COMMISSION_COLUMNS`).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pandas as pd

from .betfair_net import chunked, retry_betfair_call
from .csv_utils import decimal_key
from .market_status import (
    _cell,
    _fmt_utc,
    _now_utc,
    _parse_utc,
    is_pending_status,
)

logger = logging.getLogger(__name__)

COMMISSION_FILENAME = "market_commission.csv"

COMMISSION_COLUMNS: list[str] = [
    "marketId",
    "eventTypeId",
    # Betfair's settledDate on the grouped row: the market's latest leg.
    "settledDateUtc",
    "betCount",
    # Sum of the per-bet profits, as Betfair aggregates them.
    "grossProfit",
    # The whole-market charge; 0.0 on a losing or still-pending market.
    "commission",
    # When this row was read. Compared with the status file's
    # closedObservedUtc to tell a pre-close placeholder from a final figure.
    "fetchedUtc",
]

# Betfair's page cap for listClearedOrders.
DEFAULT_PAGE_SIZE = 200

# Explicit-id re-queries still need a settledDateRange. Grouped rows are
# only served for about a year, so asking further back finds nothing; the
# range is sent whole rather than in date chunks because the id filter, not
# the range, bounds the rows returned.
DEFAULT_REQUERY_LOOKBACK_DAYS = 365

# Self-heal after a failed step, and the first-run seed: canonical markets
# settled within this many days that have no row in the store yet are read
# by explicit id on the next run. A window the step missed (Betfair down at
# 06:00) would otherwise stay commission-unknown for good, because the
# scheduler's next window never touches those markets again. Report windows
# look back a week; a fortnight leaves room for a run or two to fail.
DEFAULT_RECENT_DAYS = 14

# Ceiling on that seed per run, newest settlements first: a first run after
# deploy on a year-old canonical must not stall the pipeline. The rest is
# picked up on later runs, or all at once by ``backfill-commission``.
DEFAULT_MAX_RECENT_UNKNOWN = 2_000

# A winning market whose stored commission is zero is a pre-close
# placeholder (Betfair charges on every win), unless the win is so small
# that the charge rounds to nothing. Betfair rounds commission to the
# nearest cent: under half a cent is 0.00, from half a cent 0.01 (7-cent
# wins were charged 0.01). Rates vary by market, from about 3% to about
# 10%, so whether a small win's charge rounds to zero depends on the
# market's rate, which is not stored. Three bands:
#
# - up to GENUINE_ZERO_MAX_GROSS (10 cents): accepted at once, as before.
#   Zero is genuine here at rates up to about 5%; at higher rates a
#   pre-close placeholder could be taken as final, an error of at most one
#   cent per market. Nearly every zero-commission win checked against a
#   live store was in this band; the rest were open outrights.
# - up to PLACEHOLDER_MIN_GROSS (15 cents): zero is genuine at the lowest
#   rates (half a cent at 3.3% is just over 15 cents) but not at typical ones, so
#   it is accepted only from a read taken CONFIRM_ZERO_AFTER the market's
#   last leg settled -- by then a pre-close placeholder has been replaced.
#   An 11-cent win still at $0.00 thirteen days after closing is the case
#   that showed 10 cents alone was too tight.
# - above that: zero is always the placeholder; the market is read again.
GENUINE_ZERO_MAX_GROSS = 0.10
PLACEHOLDER_MIN_GROSS = 0.15
CONFIRM_ZERO_AFTER = timedelta(hours=24)

# The store is never pruned: the report's Year to date section reads a
# full year of it, and a year of markets is a few megabytes of CSV.

# Ids per explicit re-query call. Only ever-pending markets are re-queried
# (a handful at a time), so this is a ceiling, not a tuning knob.
DEFAULT_REQUERY_BATCH = 50


def is_placeholder_commission(
    gross: Any,
    commission: Any,
    *,
    fetched_utc: Any = None,
    settled_utc: Any = None,
) -> bool:
    """
    True when a stored zero commission cannot yet be taken as final (see
    the bands above :data:`GENUINE_ZERO_MAX_GROSS`). ``fetched_utc`` and
    ``settled_utc`` are the store row's read time and last settled leg;
    without both, a zero in the middle band stays a placeholder. Non-numeric
    amounts are never a placeholder; a missing amount is reported as unknown
    by other means.
    """
    try:
        if pd.isna(gross) or pd.isna(commission):
            return False
        won, charged = float(gross), float(commission)
    except (TypeError, ValueError):
        return False
    if charged != 0.0 or won <= GENUINE_ZERO_MAX_GROSS:
        return False
    if won > PLACEHOLDER_MIN_GROSS:
        return True
    read_at = pd.to_datetime(fetched_utc, utc=True, errors="coerce")
    settled_at = pd.to_datetime(settled_utc, utc=True, errors="coerce")
    if pd.isna(read_at) or pd.isna(settled_at):
        return True
    return read_at - settled_at < CONFIRM_ZERO_AFTER


@dataclass(frozen=True)
class MarketCommission:
    market_id: str
    event_type_id: str
    settled_date_utc: str
    bet_count: int
    gross_profit: float
    commission: float


@dataclass(frozen=True)
class CommissionResult:
    attempted: bool
    fetched: int
    requeried: int
    message: str
    path: Path | None = None


# -----------------------------
# Persistence
# -----------------------------


def resolve_commission_path(cache_dir: Path) -> Path:
    return Path(cache_dir) / COMMISSION_FILENAME


def empty_commission_frame() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=str) for c in COMMISSION_COLUMNS})


def load_market_commission(path: Path) -> pd.DataFrame:
    """
    Load the commission file as strings. A missing file is an empty frame;
    an unreadable one raises so the caller decides -- the runner must not
    overwrite a corrupt file with one that has forgotten a year of charges.
    """
    path = Path(path)
    if not path.exists():
        return empty_commission_frame()
    # dtype=str for the same reason as the canonical: inferred types would
    # rewrite marketId "1.251500100" as 1.2515001.
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    for col in COMMISSION_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df[COMMISSION_COLUMNS]


def save_market_commission(df: pd.DataFrame, path: Path) -> None:
    """Write via a temp file and rename so a crash cannot leave a torn file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    try:
        df.reindex(columns=COMMISSION_COLUMNS).to_csv(tmp_path, index=False)
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink()


# -----------------------------
# Betfair: listClearedOrders groupBy=MARKET
# -----------------------------


def _parse_grouped_row(row: Any) -> MarketCommission | None:
    """
    Turn one grouped-by-market response row into a record.

    Returns ``None`` for a row without a usable marketId, and for one that
    omits ``profit`` (skipped with a warning; see below). An unparseable
    amount raises: a silently zeroed market would read as commission-free,
    wrong in a way nobody would notice. A row that omits ``commission``
    altogether is taken as 0.0 only when the market lost (Betfair charges
    nothing on a loss); on a winning market the row is skipped with a
    warning, leaving the market commission-unknown for the recent-market
    seed to read again, rather than recording a trusted $0.00.
    """
    if not isinstance(row, dict):
        raise TypeError(
            f"Unexpected clearedOrders row type {type(row).__name__}; expected dict."
        )
    market_id = str(row.get("marketId") or "").strip()
    if not market_id:
        return None
    raw_profit = row.get("profit")
    if raw_profit is None or raw_profit == "":
        # Not the same as a profit of 0: a stored $0.00 gross is trusted by
        # the feed over the sum of the market's bets.
        logger.warning(
            "Market %s: grouped row carries no profit; skipped, so the "
            "market stays commission-unknown and is asked for again.",
            market_id,
        )
        return None
    try:
        gross = float(raw_profit)
        bet_count = int(row.get("betCount", 0) or 0)
        raw_commission = row.get("commission")
        if raw_commission is None or raw_commission == "":
            if gross > 0:
                logger.warning(
                    "Market %s: winning grouped row carries no commission; "
                    "skipped so it stays commission-unknown.",
                    market_id,
                )
                return None
            commission = 0.0
        else:
            commission = float(raw_commission)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Market {market_id}: unparseable grouped amounts {row!r}"
        ) from exc
    return MarketCommission(
        market_id=market_id,
        event_type_id=str(row.get("eventTypeId") or "").strip(),
        settled_date_utc=str(row.get("settledDate") or "").strip(),
        bet_count=bet_count,
        gross_profit=gross,
        commission=commission,
    )


def fetch_grouped_markets(
    client: Any,
    from_dt: datetime,
    to_dt: datetime,
    *,
    market_ids: list[str] | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_retries: int = 5,
) -> list[MarketCommission]:
    """
    Every grouped-by-market row whose latest leg settled in ``[from_dt,
    to_dt)``, optionally restricted to ``market_ids``. Pages until Betfair
    says there is no more, with the same runaway cap as the bet download.
    """
    settled_range = {"from": _fmt_utc(from_dt), "to": _fmt_utc(to_dt)}
    rows: list[MarketCommission] = []
    from_record = 0
    max_pages = 10_000
    for _page in range(max_pages):
        kwargs: dict[str, Any] = {
            "bet_status": "SETTLED",
            "settled_date_range": settled_range,
            "group_by": "MARKET",
            "from_record": from_record,
            "record_count": page_size,
            "lightweight": True,
        }
        if market_ids:
            kwargs["market_ids"] = list(market_ids)
        data = retry_betfair_call(
            partial(client.betting.list_cleared_orders, **kwargs),
            max_attempts=max_retries,
        )
        if not isinstance(data, dict):
            raise TypeError(
                f"Unexpected listClearedOrders response type "
                f"{type(data).__name__}; expected dict."
            )
        batch = data.get("clearedOrders") or []
        if not batch:
            break
        for raw in batch:
            parsed = _parse_grouped_row(raw)
            if parsed is not None:
                rows.append(parsed)
        from_record += page_size
        if data.get("moreAvailable") is False:
            break
    else:
        raise RuntimeError(
            f"Grouped cleared-orders pagination exceeded {max_pages:,} pages; "
            "aborting rather than looping unattended."
        )
    return rows


def fetch_commission_for_window(
    client: Any,
    from_dt: datetime,
    to_dt: datetime,
    *,
    chunk_days: int = 30,
    status_cb: Callable[[str], None] | None = None,
    sleep_seconds: float = 0.2,
    sleep: Callable[[float], Any] = time.sleep,
) -> list[MarketCommission]:
    """Grouped rows for a window, in the same date chunks as the bet download."""
    from .downloader_core import _build_datetime_chunks

    chunks = _build_datetime_chunks(from_dt, to_dt, chunk_days)
    rows: list[MarketCommission] = []
    for idx, (c_from, c_to) in enumerate(chunks, start=1):
        if idx > 1:
            sleep(sleep_seconds)
        if status_cb and len(chunks) > 1:
            status_cb(
                f"Commission chunk {idx}/{len(chunks)}: "
                f"{c_from:%Y-%m-%d %H:%M} -> {c_to:%Y-%m-%d %H:%M} (exclusive)"
            )
        rows.extend(fetch_grouped_markets(client, c_from, c_to))
    return rows


def fetch_commission_for_markets(
    client: Any,
    market_ids: Iterable[str],
    *,
    now: datetime | None = None,
    lookback_days: int = DEFAULT_REQUERY_LOOKBACK_DAYS,
    batch_size: int = DEFAULT_REQUERY_BATCH,
    sleep_seconds: float = 0.2,
    sleep: Callable[[float], Any] = time.sleep,
) -> list[MarketCommission]:
    """Grouped rows for explicit ids, whatever window their latest leg is in."""
    requested = [str(m).strip() for m in market_ids if str(m).strip()]
    if not requested:
        return []
    now_utc = _now_utc(now)
    from_dt = now_utc - timedelta(days=lookback_days)
    rows: list[MarketCommission] = []
    for idx, batch in enumerate(chunked(requested, batch_size)):
        if idx:
            sleep(sleep_seconds)
        rows.extend(fetch_grouped_markets(client, from_dt, now_utc, market_ids=batch))
    return rows


# -----------------------------
# Selection and merge
# -----------------------------


def select_requery_markets(
    df_status: pd.DataFrame | None,
    df_commission: pd.DataFrame,
) -> list[str]:
    """
    Markets whose stored commission cannot yet be trusted: every market the
    status file has ever seen pending that is either still pending, has no
    commission row, or whose row was read before the close was observed.
    A market CLOSED at first sight (racing, match odds) is never here; its
    first read is final.
    """
    if (
        df_status is None
        or df_status.empty
        or "firstPendingUtc" not in df_status
        or "closedObservedUtc" not in df_status
    ):
        return []
    ever_pending = df_status[df_status["firstPendingUtc"].map(_cell) != ""]
    if ever_pending.empty:
        return []

    fetched_by_key: dict[str, pd.Timestamp] = {}
    if df_commission is not None and not df_commission.empty:
        fetched = _parse_utc(df_commission["fetchedUtc"])
        fetched_by_key = dict(
            zip(df_commission["marketId"].map(decimal_key), fetched, strict=True)
        )

    closed_at = _parse_utc(ever_pending["closedObservedUtc"])
    result: list[str] = []
    for (_, rec), closed in zip(ever_pending.iterrows(), closed_at, strict=True):
        mid = _cell(rec.get("marketId")).strip()
        if not mid:
            continue
        if is_pending_status(rec.get("status")):
            result.append(mid)
            continue
        fetched_at = fetched_by_key.get(decimal_key(mid))
        if (
            fetched_at is None
            or pd.isna(fetched_at)
            or pd.isna(closed)
            or fetched_at < closed
        ):
            result.append(mid)
    return result


def select_recent_unknown_markets(
    df_canonical: pd.DataFrame | None,
    df_commission: pd.DataFrame,
    *,
    now: datetime | None = None,
    recent_days: int = DEFAULT_RECENT_DAYS,
    max_markets: int = DEFAULT_MAX_RECENT_UNKNOWN,
) -> list[str]:
    """
    Canonical markets settled in the last ``recent_days`` with no usable
    row in the store, newest first, capped at ``max_markets``. This is the
    self-heal for a window the step missed and the seed on a first run.

    A row that predates a leg the canonical holds is not usable: the step
    failed when that leg settled, and the report treats the row as stale.
    Nor is a row showing zero commission on a win where that zero may be a
    placeholder (:func:`is_placeholder_commission`). Betfair charges on every such win, so that reading is
    its pre-close placeholder -- stored when the status step had failed and so
    had not yet recorded the market as pending. If the market then closed
    before the next run, the status file only ever saw it CLOSED and the
    ever-pending rule never fires; re-reading such rows for a fortnight
    catches the final figure once the market closes.
    """
    if (
        df_canonical is None
        or df_canonical.empty
        or "marketId" not in df_canonical.columns
        or "settledDate" not in df_canonical.columns
    ):
        return []
    # Usable rows, keyed by market, with the latest leg the row covered. A
    # row whose settlement predates a leg the canonical holds is a stale
    # read (the step failed when the later leg settled); the report already
    # refuses to trust it, so it must be read again or it stays unknown.
    known: dict[str, pd.Timestamp] = {}
    if df_commission is not None and not df_commission.empty:
        amounts = pd.to_numeric(df_commission["commission"], errors="coerce")
        gross = pd.to_numeric(df_commission["grossProfit"], errors="coerce")
        covered = _parse_utc(df_commission["settledDateUtc"])
        read_at = _parse_utc(df_commission["fetchedUtc"])
        for mid, amount, won, upto, read in zip(
            df_commission["marketId"], amounts, gross, covered, read_at, strict=True
        ):
            if pd.isna(amount):
                continue
            if is_placeholder_commission(
                won, amount, fetched_utc=read, settled_utc=upto
            ):
                continue  # placeholder on a winning market: read it again
            known[decimal_key(_cell(mid))] = upto

    settled = _parse_utc(df_canonical["settledDate"])
    cutoff = pd.Timestamp(_now_utc(now)) - timedelta(days=recent_days)
    recent = df_canonical.loc[settled >= cutoff, ["marketId"]].copy()
    recent["_settled"] = settled[settled >= cutoff]
    recent["marketId"] = recent["marketId"].map(_cell).str.strip()
    recent = recent[recent["marketId"] != ""]
    if recent.empty:
        return []
    # One market per numeric key, keeping the longest spelling: the
    # canonical can hold a float-damaged id next to the full one, and
    # Betfair cannot resolve the damaged form in an explicit query.
    recent["_key"] = recent["marketId"].map(decimal_key)
    recent["_len"] = recent["marketId"].str.len()
    spelling = recent.sort_values("_len").groupby("_key", sort=False)["marketId"].last()
    latest = (
        recent.groupby("_key", sort=False)["_settled"]
        .max()
        .sort_values(ascending=False)
    )
    result: list[str] = []
    for key, newest_leg in latest.items():
        mid = spelling[key]
        if key in known:
            upto = known[key]
            # A row without a settlement cannot be judged; treating it as
            # stale would re-read it on every run for good.
            if pd.isna(upto) or upto >= newest_leg:
                continue  # the row covers every leg the canonical holds
        result.append(mid)
        if len(result) >= max_markets:
            break
    return result


def merge_commission(
    df_commission: pd.DataFrame,
    observed: Iterable[MarketCommission],
    *,
    now: datetime | None = None,
) -> pd.DataFrame:
    """
    Upsert fresh grouped rows into the store; the latest read wins because a
    market's grouped totals only grow as its legs settle and its commission
    appears when it closes. Markets match on the numeric key so a damaged
    spelling and a clean one update the same row, keeping the longer id.
    """
    now_str = _fmt_utc(_now_utc(now))
    base = df_commission if df_commission is not None else empty_commission_frame()
    rows: dict[str, dict[str, str]] = {}
    for rec in base.to_dict("records"):
        mid = _cell(rec.get("marketId")).strip()
        if not mid:
            continue
        rows[decimal_key(mid)] = {c: _cell(rec.get(c)) for c in COMMISSION_COLUMNS}

    for obs in observed:
        key = decimal_key(obs.market_id)
        row = rows.get(key) or dict.fromkeys(COMMISSION_COLUMNS, "")
        if len(obs.market_id) > len(row["marketId"]):
            row["marketId"] = obs.market_id
        row["eventTypeId"] = obs.event_type_id
        row["settledDateUtc"] = obs.settled_date_utc
        row["betCount"] = str(obs.bet_count)
        row["grossProfit"] = f"{obs.gross_profit:.2f}"
        row["commission"] = f"{obs.commission:.2f}"
        row["fetchedUtc"] = now_str
        rows[key] = row

    if not rows:
        return empty_commission_frame()
    return pd.DataFrame(list(rows.values()), columns=COMMISSION_COLUMNS)


# -----------------------------
# Orchestration
# -----------------------------


def update_market_commission(
    *,
    client: Any,
    cache_dir: Path,
    from_dt: datetime | None,
    to_dt: datetime | None,
    df_status: pd.DataFrame | None = None,
    df_canonical: pd.DataFrame | None = None,
    now: datetime | None = None,
    chunk_days: int = 30,
    status_cb: Callable[[str], None] | None = None,
    sleep_seconds: float = 0.2,
    recent_days: int = DEFAULT_RECENT_DAYS,
    max_recent_unknown: int = DEFAULT_MAX_RECENT_UNKNOWN,
) -> CommissionResult:
    """
    Read grouped rows for the window (when one is given), for every
    ever-pending market whose figure is not yet final, and for every recent
    canonical market the store has never seen; merge them into the store
    and write it back. Raises on failure so the runner can report the step
    as a warning; the file is only replaced after a complete fetch.
    """

    def say(msg: str) -> None:
        if status_cb:
            try:
                status_cb(msg)
            except Exception as exc:
                logger.warning("Commission status callback failed: %s", exc)

    path = resolve_commission_path(cache_dir)
    df_commission = load_market_commission(path)

    observed: list[MarketCommission] = []
    if from_dt is not None and to_dt is not None and from_dt < to_dt:
        say(
            f"Commission: reading grouped markets {from_dt:%Y-%m-%d} -> {to_dt:%Y-%m-%d}..."
        )
        observed.extend(
            fetch_commission_for_window(
                client,
                from_dt,
                to_dt,
                chunk_days=chunk_days,
                status_cb=say,
                sleep_seconds=sleep_seconds,
            )
        )
    window_count = len(observed)

    pending = select_requery_markets(df_status, df_commission)
    unseen = select_recent_unknown_markets(
        df_canonical,
        df_commission,
        now=now,
        recent_days=recent_days,
        max_markets=max_recent_unknown,
    )
    # Markets the window read just returned need no second read.
    already = {decimal_key(o.market_id) for o in observed}
    already.update(decimal_key(m) for m in pending)
    requery = pending + [m for m in unseen if decimal_key(m) not in already]
    if requery:
        say(
            f"Commission: re-reading {len(pending):,} ever-pending and "
            f"{len(requery) - len(pending):,} unread recent market(s) by id..."
        )
        observed.extend(
            fetch_commission_for_markets(
                client, requery, now=now, sleep_seconds=sleep_seconds
            )
        )

    if not observed and not requery:
        return CommissionResult(
            attempted=True,
            fetched=0,
            requeried=0,
            message="Commission: nothing to read.",
            path=path,
        )

    merged = merge_commission(df_commission, observed, now=now)
    save_market_commission(merged, path)
    # A market read in the window and again by id appears twice in
    # ``observed``; the later read is the one stored, so it is the one
    # counted, or the message would report that market's commission twice.
    latest_read = {decimal_key(o.market_id): o for o in observed}
    total_commission = sum(o.commission for o in latest_read.values())
    msg = (
        f"Commission: read {window_count:,} market(s) in window and "
        f"{len(requery):,} re-queried; {len(merged):,} market(s) on file; "
        f"{total_commission:,.2f} commission in this read."
    )
    say(msg)
    return CommissionResult(
        attempted=True,
        fetched=len(observed),
        requeried=len(requery),
        message=msg,
        path=path,
    )
