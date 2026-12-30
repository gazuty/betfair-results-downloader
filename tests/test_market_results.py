"""The results feed the dashboard ingests: what is held back, what is final."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from betfair_results_downloader.commission import (
    COMMISSION_COLUMNS,
    resolve_commission_path,
    save_market_commission,
)
from betfair_results_downloader.market_results import (
    FEED_COLUMNS,
    FEED_FILENAME,
    META_FILENAME,
    SCHEMA_VERSION,
    build_market_results,
    build_market_results_from_disk,
    write_market_results,
)
from betfair_results_downloader.market_status import (
    STATUS_COLUMNS,
    resolve_status_path,
    save_market_status,
)
from betfair_results_downloader.racecard import RACECARD_COLUMNS

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)


def _bets(rows: list[tuple]) -> pd.DataFrame:
    """(betId, marketId, eventTypeId, settledDate, profit, eventDesc, marketDesc)."""
    return pd.DataFrame(
        rows,
        columns=[
            "betId",
            "marketId",
            "eventTypeId",
            "settledDate",
            "profit",
            "evt_eventName",
            "mkt_marketName",
        ],
    ).astype(str)


def _store(rows: list[tuple]) -> pd.DataFrame:
    """(marketId, eventTypeId, settledDateUtc, betCount, gross, commission, fetchedUtc)."""
    return pd.DataFrame(rows, columns=COMMISSION_COLUMNS).astype(str)


def _status(rows: list[tuple], source: str = "book") -> pd.DataFrame:
    """
    (marketId, status, firstPendingUtc, closedObservedUtc[, lastPendingUtc]).

    Without the fifth value the row is as the status file held it before
    ``lastPendingUtc`` was recorded: an empty cell.
    """
    return pd.DataFrame(
        [
            {
                "marketId": row[0],
                "status": row[1],
                "activeRunners": "0",
                "source": source,
                "checkedUtc": "2026-11-14T11:00:00Z",
                "firstPendingUtc": row[2],
                "closedObservedUtc": row[3],
                "lastPendingUtc": row[4] if len(row) > 4 else "",
            }
            for row in rows
        ],
        columns=STATUS_COLUMNS,
    )


_ALL_CLOSED = object()


def _closed_for(bets: pd.DataFrame) -> pd.DataFrame:
    """Status rows recording every market in ``bets`` as closed at first sight."""
    ids = sorted({m for m in bets["marketId"] if m})
    return _status([(m, "CLOSED", "", "2026-11-14T11:00:00Z") for m in ids])


def _build(
    bets, store, status=_ALL_CLOSED, racecard=None, catalogue=None, venue_store=None
):
    # By default every market has been seen closed, as the status step
    # records every market a run touches; tests about missing or pending
    # status pass their own.
    if status is _ALL_CLOSED:
        status = _closed_for(bets)
    return build_market_results(
        bets,
        market_status=status,
        market_commission=store,
        racecard=racecard,
        catalogue=catalogue,
        now=NOW,
        venue_store=venue_store,
    )


def test_a_settled_market_is_one_row_net_of_commission() -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            ),
            (
                "2",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "-4.0",
                "A v B",
                "Correct Score",
            ),
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "2",
                "6.00",
                "0.30",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    result = _build(bets, store)

    assert list(result.feed.columns) == FEED_COLUMNS
    row = result.feed.iloc[0].to_dict()
    assert row["market"] == "Football / A v B : Correct Score"
    assert row["nameSource"] == "item_description"
    assert (row["grossProfit"], row["commission"], row["netProfit"]) == (6.0, 0.3, 5.7)
    assert row["betCount"] == 2
    # Sydney local time, the shape of the website download's Settled date.
    assert row["settledLocal"] == "2026-11-14 19:00:00"
    assert row["settledUtc"] == "2026-11-14T08:00:00Z"
    assert result.warnings == []


def test_a_partially_settled_market_is_held_until_it_closes_then_counted_once() -> None:
    legs = [
        (
            "1",
            "1.200",
            "3",
            "2026-03-12T13:40:00.000Z",
            "130.00",
            "Invented Open 2026",
            "Winner",
        ),
        (
            "2",
            "1.200",
            "3",
            "2026-03-15T22:20:00.000Z",
            "-140.00",
            "Invented Open 2026",
            "Winner",
        ),
    ]
    store = _store(
        [
            (
                "1.200",
                "3",
                "2026-03-15T22:20:00.000Z",
                "2",
                "-10.00",
                "0.00",
                "2026-03-16T13:00:00Z",
            )
        ]
    )

    still_open = _build(
        _bets(legs[:1]),
        store,
        _status([("1.200", "OPEN", "2026-03-12T19:00:00Z", "")]),
    )
    assert still_open.feed.empty
    assert still_open.meta["heldPendingMarkets"] == 1

    closed = _build(
        _bets(legs),
        store,
        _status([("1.200", "CLOSED", "2026-03-12T19:00:00Z", "2026-03-16T08:00:00Z")]),
    )
    assert len(closed.feed) == 1
    row = closed.feed.iloc[0]
    # The whole market, once -- not the interim leg in one week and the
    # whole market again in another -- dated at its last leg, which settled
    # inside one run interval of the close being observed (this row predates
    # lastPendingUtc), not at the run that noticed.
    assert row["netProfit"] == -10.00
    assert row["settledUtc"] == "2026-03-15T22:20:00Z"
    assert row["settledLocal"] == "2026-03-16 09:20:00"


def test_an_outright_whose_last_leg_is_days_older_than_its_close_appears_at_the_close() -> (
    None
):
    # Every bet was on a runner eliminated early; the market closed days
    # later without settling anything else for this account. Its last leg
    # says nothing about when it closed, and dating it there would put it
    # back in a week already published.
    legs = [
        ("1", "1.200", "3", "2026-03-12T13:40:00.000Z", "-10.00", "Players", "Winner")
    ]
    store = _store(
        [
            (
                "1.200",
                "3",
                "2026-03-12T13:40:00.000Z",
                "1",
                "-10.00",
                "0.00",
                "2026-03-16T13:00:00Z",
            )
        ]
    )
    closed = _build(
        _bets(legs),
        store,
        _status([("1.200", "CLOSED", "2026-03-12T19:00:00Z", "2026-03-16T08:00:00Z")]),
    )
    assert closed.feed.iloc[0]["settledUtc"] == "2026-03-16T08:00:00Z"


def test_a_leg_settled_after_the_first_look_but_days_before_the_close_does_not_date_it() -> (
    None
):
    # Seen open on the 12th, a second runner eliminated on the 13th, closed
    # on the 16th: still an outright that finished days after its last leg.
    legs = [
        ("1", "1.200", "3", "2026-03-12T13:40:00.000Z", "-5.00", "Players", "Winner"),
        ("2", "1.200", "3", "2026-03-13T22:00:00.000Z", "-5.00", "Players", "Winner"),
    ]
    store = _store(
        [
            (
                "1.200",
                "3",
                "2026-03-13T22:00:00.000Z",
                "2",
                "-10.00",
                "0.00",
                "2026-03-16T13:00:00Z",
            )
        ]
    )
    closed = _build(
        _bets(legs),
        store,
        _status([("1.200", "CLOSED", "2026-03-12T19:00:00Z", "2026-03-16T08:00:00Z")]),
    )
    assert closed.feed.iloc[0]["settledUtc"] == "2026-03-16T08:00:00Z"


def _winner_market(last_leg: str, status_row: tuple) -> pd.Series:
    """One two-leg Winner market, closed, with ``last_leg`` as its final leg."""
    legs = [
        ("1", "1.200", "2", "2026-03-10T10:00:00.000Z", "-5.00", "Open", "Winner"),
        ("2", "1.200", "2", last_leg, "25.00", "Open", "Winner"),
    ]
    store = _store(
        [("1.200", "2", last_leg, "2", "20.00", "1.08", "2026-03-20T00:00:00Z")]
    )
    return _build(_bets(legs), store, _status([status_row])).feed.iloc[0]


def test_an_interim_leg_followed_by_a_run_that_still_saw_the_market_open() -> None:
    """
    The account's semi-finalist loses on Saturday 10:00; runs at 16:00 and
    midnight still see the market open; the final settles and the close is
    observed Sunday 07:00. The Saturday leg is only 21 hours before that,
    but it is not the close, and dating the market there would put it back
    in a day already published.
    """
    row = _winner_market(
        "2026-03-14T10:00:00.000Z",
        (
            "1.200",
            "CLOSED",
            "2026-03-10T13:00:00Z",
            "2026-03-15T07:00:00Z",
            "2026-03-15T00:00:00Z",  # last seen open, 14 hours after the leg
        ),
    )
    assert row["settledUtc"] == "2026-03-15T07:00:00Z"
    assert row["netProfit"] == 18.92


def test_a_leg_settled_after_the_market_was_last_seen_open_is_its_settlement() -> None:
    row = _winner_market(
        "2026-03-15T05:00:00.000Z",
        (
            "1.200",
            "CLOSED",
            "2026-03-10T13:00:00Z",
            "2026-03-15T07:00:00Z",
            "2026-03-15T00:00:00Z",
        ),
    )
    assert row["settledUtc"] == "2026-03-15T05:00:00Z"


@pytest.mark.parametrize(
    ("last_leg", "expected"),
    [
        # Bets settle, then Betfair marks the market CLOSED: a leg up to an
        # hour before the last open sighting is still the settlement.
        ("2026-03-14T23:00:00.000Z", "2026-03-14T23:00:00Z"),
        # One second older than that: an interim leg.
        ("2026-03-14T22:59:59.000Z", "2026-03-15T07:00:00Z"),
    ],
)
def test_the_settlement_lag_before_the_last_open_sighting(last_leg, expected) -> None:
    row = _winner_market(
        last_leg,
        (
            "1.200",
            "CLOSED",
            "2026-03-10T13:00:00Z",
            "2026-03-15T07:00:00Z",
            "2026-03-15T00:00:00Z",
        ),
    )
    assert row["settledUtc"] == expected


@pytest.mark.parametrize(
    ("last_leg", "expected"),
    [
        # No lastPendingUtc on the row: the last open sighting is taken as
        # one run interval (10h) before the observed close, less the lag.
        ("2026-03-14T20:00:00.000Z", "2026-03-14T20:00:00Z"),
        ("2026-03-14T19:59:59.000Z", "2026-03-15T07:00:00Z"),
    ],
)
def test_a_status_row_from_before_last_pending_was_recorded(last_leg, expected) -> None:
    row = _winner_market(
        last_leg,
        ("1.200", "CLOSED", "2026-03-10T13:00:00Z", "2026-03-15T07:00:00Z"),
    )
    assert row["settledUtc"] == expected


def test_a_closed_row_with_no_observed_close_is_left_at_its_last_leg() -> None:
    # A hand-repaired row: seen pending, CLOSED, close time blank. Nothing
    # was re-dated, so there is no observed close to choose against.
    row = _winner_market(
        "2026-03-14T10:00:00.000Z",
        ("1.200", "CLOSED", "2026-03-10T13:00:00Z", "", "2026-03-15T00:00:00Z"),
    )
    assert row["settledUtc"] == "2026-03-14T10:00:00Z"


def test_the_feed_is_sorted_by_the_time_it_publishes() -> None:
    """A market moved to its leg's time must take its place in the order."""
    legs = [
        # Closed at first sight, settled between the other market's leg and
        # its observed close.
        ("1", "1.100", "1", "2026-03-15T06:00:00.000Z", "5.00", "A v B", "CS"),
        ("2", "1.200", "2", "2026-03-15T05:00:00.000Z", "25.00", "Open", "Winner"),
    ]
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-03-15T06:00:00.000Z",
                "1",
                "5.00",
                "0.25",
                "2026-03-20T00:00:00Z",
            ),
            (
                "1.200",
                "2",
                "2026-03-15T05:00:00.000Z",
                "1",
                "25.00",
                "1.35",
                "2026-03-20T00:00:00Z",
            ),
        ]
    )
    status = _status(
        [
            ("1.100", "CLOSED", "", "2026-03-15T07:00:00Z"),
            (
                "1.200",
                "CLOSED",
                "2026-03-10T13:00:00Z",
                "2026-03-15T07:00:00Z",
                "2026-03-15T00:00:00Z",
            ),
        ]
    )
    feed = _build(_bets(legs), store, status).feed
    assert feed["marketId"].tolist() == ["1.200", "1.100"]
    assert feed["settledUtc"].is_monotonic_increasing


def test_a_race_caught_mid_settlement_keeps_its_real_settled_time() -> None:
    """
    A run that lands between a void leg and the result sees the race open;
    the next run sees it closed hours later. The feed must not stamp the
    race with that run's time (23:00 one day became 06:00 the next).
    """
    legs = [
        (
            "1",
            "1.300",
            "7",
            "2026-10-02T22:40:00.000Z",
            "0.00",
            "09:45 Sometrack",
            "Win",
        ),
        (
            "2",
            "1.300",
            "7",
            "2026-10-02T23:50:00.000Z",
            "27.50",
            "09:45 Sometrack",
            "Win",
        ),
    ]
    store = _store(
        [
            (
                "1.300",
                "7",
                "2026-10-02T23:50:00.000Z",
                "2",
                "27.50",
                "2.00",
                "2026-10-03T09:01:00Z",
            )
        ]
    )
    result = _build(
        _bets(legs),
        store,
        _status(
            [
                (
                    "1.300",
                    "CLOSED",
                    "2026-10-02T23:00:00Z",
                    "2026-10-03T09:00:00Z",
                    "2026-10-02T23:00:00Z",
                )
            ]
        ),
    )
    row = result.feed.iloc[0]
    assert row["settledUtc"] == "2026-10-02T23:50:00Z"
    assert (row["grossProfit"], row["commission"], row["netProfit"]) == (
        27.5,
        2.0,
        25.5,
    )


def test_unknown_commission_is_held_back_not_published_as_zero() -> None:
    bets = _bets(
        [("1", "1.300", "7", "2026-11-14T08:00:00.000Z", "20.0", "18:01 Morph", "Win")]
    )
    # Zero commission on a $20 win: the pre-close placeholder.
    store = _store(
        [
            (
                "1.300",
                "7",
                "2026-11-14T08:00:00.000Z",
                "1",
                "20.00",
                "0.00",
                "2026-11-14T08:05:00Z",
            )
        ]
    )
    result = _build(bets, store)

    assert result.feed.empty
    assert result.meta["heldCommissionUnknownMarkets"] == 1
    assert result.warnings == []  # four hours old: late, not stuck


def test_a_market_stuck_without_commission_past_48_hours_warns() -> None:
    bets = _bets(
        [("1", "1.300", "7", "2026-11-11T08:00:00.000Z", "20.0", "18:01 Morph", "Win")]
    )
    result = _build(bets, store=_store([]))

    assert result.meta["heldCommissionUnknownMarkets"] == 1
    assert result.meta["oldestCommissionUnknownHours"] == 76.0
    assert len(result.warnings) == 1 and "76h ago" in result.warnings[0]


def test_a_zero_commission_above_15_cents_stays_held_however_late_it_is_read() -> None:
    # The feed and the DM report use one rule: above 15 cents a zero is
    # always the pre-close placeholder, even read days after the close.
    bets = _bets(
        [
            (
                "1",
                "1.500",
                "7",
                "2026-10-28T04:10:00.000Z",
                "412.00",
                "15:10 Bendigo",
                "Win",
            )
        ]
    )
    status = _status([("1.500", "CLOSED", "", "2026-10-28T08:00:00Z")])
    store = _store(
        [
            (
                "1.500",
                "7",
                "2026-10-28T04:10:00.000Z",
                "24",
                "412.00",
                "0.00",
                "2026-11-10T22:00:00Z",
            )
        ]
    )
    result = _build(bets, store, status)
    assert result.feed.empty
    assert result.meta["heldCommissionUnknownMarkets"] == 1
    assert "held back for unknown commission" in result.warnings[0]
    assert "backfill-commission" in result.warnings[0]


def test_a_small_zero_confirmed_after_settlement_is_published() -> None:
    # Market 1.200000111: won $0.11, still $0.00 thirteen days after closing.
    bets = _bets(
        [
            (
                "1",
                "1.200000111",
                "7",
                "2026-10-28T04:10:00.000Z",
                "0.11",
                "15:10 Bendigo",
                "Win",
            )
        ]
    )
    store = _store(
        [
            (
                "1.200000111",
                "7",
                "2026-10-28T04:10:00.000Z",
                "24",
                "0.11",
                "0.00",
                "2026-11-10T22:00:00Z",
            )
        ]
    )
    assert _build(bets, store).feed["netProfit"].tolist() == [0.11]
    early = store.assign(fetchedUtc="2026-10-28T05:00:00Z")
    assert _build(bets, early).feed.empty


def test_a_zero_on_a_market_that_was_ever_pending_stays_unknown() -> None:
    bets = _bets(
        [("1", "1.400", "2", "2026-10-28T04:10:00.000Z", "5.0", "Open 2026", "Winner")]
    )
    status = _status(
        [("1.400", "CLOSED", "2026-10-01T00:00:00Z", "2026-10-28T08:00:00Z")]
    )
    store = _store(
        [
            (
                "1.400",
                "2",
                "2026-10-28T04:10:00.000Z",
                "1",
                "5.00",
                "0.00",
                "2026-10-25T00:00:00Z",
            )
        ]
    )
    assert _build(bets, store, status).feed.empty


def test_betfairs_whole_market_gross_wins_over_the_canonical_sum() -> None:
    # The canonical still holds a bet Betfair later took out of the market
    # (it stays under its own betId); the website and the store both say -2.00.
    bets = _bets(
        [
            (
                "1",
                "1.200000222",
                "7",
                "2026-10-24T18:55:00.000Z",
                "-2.0",
                "05:48 Sometrack",
                "Win",
            ),
            (
                "2",
                "1.200000222",
                "7",
                "2026-10-24T19:05:00.000Z",
                "-2.0",
                "05:48 Sometrack",
                "Win",
            ),
        ]
    )
    store = _store(
        [
            (
                "1.200000222",
                "7",
                "2026-10-24T19:05:00.000Z",
                "1",
                "-2.00",
                "0.00",
                "2026-10-25T00:00:00Z",
            )
        ]
    )
    result = _build(bets, store)

    row = result.feed.iloc[0]
    assert (row["grossProfit"], row["netProfit"], row["betCount"]) == (-2.0, -2.0, 1)
    assert result.meta["canonicalGrossMismatchMarkets"] == 1


def test_a_float_damaged_market_id_is_spelled_as_betfair_spells_it() -> None:
    bets = _bets(
        [
            (
                "1",
                "1.20000033",
                "1",
                "2026-01-18T12:30:00.000Z",
                "-40.0",
                "Eastfield v Westbury",
                "Match Odds",
            )
        ]
    )
    store = _store(
        [
            (
                "1.200000330",
                "1",
                "2026-01-18T12:30:00.000Z",
                "1",
                "-40.00",
                "0.00",
                "2026-09-13T10:00:00Z",
            )
        ]
    )
    assert _build(bets, store).feed["marketId"].tolist() == ["1.200000330"]


def test_rows_without_a_market_id_are_counted_but_never_alert() -> None:
    bets = _bets([("1", "", "7", "2026-01-01T00:00:00.000Z", "3.0", "", "")])
    result = _build(bets, _store([]))
    assert result.feed.empty
    assert result.meta["heldNoMarketIdRows"] == 1
    assert result.meta["heldCommissionUnknownMarkets"] == 0
    assert result.warnings == []


def test_a_recent_market_with_no_status_row_is_held_back() -> None:
    # The status step failed or has not reached it: publishing would treat
    # a newly opened outright as finished.
    bets = _bets(
        [("1", "1.100", "2", "2026-11-14T08:00:00.000Z", "-3.0", "Open 2026", "Winner")]
    )
    store = _store(
        [
            (
                "1.100",
                "2",
                "2026-11-14T08:00:00.000Z",
                "1",
                "-3.00",
                "0.00",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    result = _build(bets, store, status=_status([]))
    assert result.feed.empty
    assert result.meta["heldStatusUncheckedMarkets"] == 1
    # Settled four hours ago: the next run will check it, so no warning yet.
    assert result.warnings == []


def test_a_market_without_status_for_two_days_is_warned_about() -> None:
    """Every run seeds unrecorded markets, so two days without a row is a fault."""
    bets = _bets(
        [("1", "1.100", "2", "2026-11-11T08:00:00.000Z", "-3.0", "Open 2026", "Winner")]
    )
    store = _store(
        [
            (
                "1.100",
                "2",
                "2026-11-11T08:00:00.000Z",
                "1",
                "-3.00",
                "0.00",
                "2026-11-11T09:00:00Z",
            )
        ]
    )
    result = _build(bets, store, status=_status([]))
    assert result.feed.empty
    assert len(result.warnings) == 1
    assert "1 market(s) held back with no settlement status" in result.warnings[0]
    assert "Market status" in result.warnings[0]


def test_a_market_the_status_seed_cannot_reach_is_held_but_not_warned() -> None:
    """With no event type the any-age seed skips it; a warning could never clear."""
    bets = _bets(
        [("1", "1.100", "", "2026-10-01T08:00:00.000Z", "-3.0", "Open 2026", "Winner")]
    )
    result = _build(bets, _store([]), status=_status([]))
    assert result.meta["heldStatusUncheckedMarkets"] == 1
    assert not any("no settlement status" in w for w in result.warnings)


def test_an_old_race_with_no_status_row_predates_tracking_and_is_final() -> None:
    bets = _bets(
        [("1", "1.100", "7", "2026-08-01T08:00:00.000Z", "-3.0", "18:01 Morph", "Win")]
    )
    store = _store(
        [
            (
                "1.100",
                "7",
                "2026-08-01T08:00:00.000Z",
                "1",
                "-3.00",
                "0.00",
                "2026-08-02T09:00:00Z",
            )
        ]
    )
    result = _build(bets, store, status=None)
    assert result.feed["netProfit"].tolist() == [-3.0]
    assert result.meta["heldStatusUncheckedMarkets"] == 0


def test_an_old_outright_with_no_status_row_is_held_until_checked() -> None:
    # Its latest leg is months old, but outrights stay open for months; a
    # losing leg's zero commission would otherwise publish it as finished.
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-08-01T08:00:00.000Z",
                "-3.0",
                "Ballon d'Or",
                "Winner",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-08-01T08:00:00.000Z",
                "1",
                "-3.00",
                "0.00",
                "2026-08-02T09:00:00Z",
            )
        ]
    )
    result = _build(bets, store, status=None)
    assert result.feed.empty
    assert result.meta["heldStatusUncheckedMarkets"] == 1
    # Once the status step records it closed, it is published.
    assert len(_build(bets, store).feed) == 1


def test_written_feed_round_trips_and_the_meta_names_its_hash(tmp_path: Path) -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    path = write_market_results(tmp_path, _build(bets, store))

    assert path == tmp_path / FEED_FILENAME
    meta = json.loads((tmp_path / META_FILENAME).read_text())
    assert meta["csvSha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert meta["schemaVersion"] == SCHEMA_VERSION
    assert meta["generatedUtc"] == "2026-11-14T12:00:00Z"
    back = pd.read_csv(path, dtype=str, keep_default_na=False)
    assert back.loc[0, "marketId"] == "1.100"
    assert back.loc[0, "netProfit"] == "9.5"
    assert not list(tmp_path.glob("*.tmp"))


def _seed_disk(tmp_path: Path, bets: pd.DataFrame, store: pd.DataFrame) -> Path:
    bets.to_csv(tmp_path / "cleared_orders_cleaned.csv", index=False)
    cache = tmp_path / ".cache"
    save_market_commission(store, resolve_commission_path(cache))
    save_market_status(_closed_for(bets), resolve_status_path(cache))
    return cache


def test_from_disk_builds_the_same_feed_as_in_memory(tmp_path: Path) -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    _seed_disk(tmp_path, bets, store)

    result = build_market_results_from_disk(tmp_path, now=NOW)
    assert result.feed["netProfit"].tolist() == [9.5]
    assert result.warnings == []


def test_from_disk_refuses_an_unreadable_status_file(tmp_path: Path) -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    cache = _seed_disk(tmp_path, bets, _store([]))
    status_path = resolve_status_path(cache)
    status_path.unlink()
    status_path.mkdir()  # unreadable as a CSV

    # Without the status a pending outright would be published as final.
    with pytest.raises(OSError):
        build_market_results_from_disk(tmp_path, now=NOW)


def test_from_disk_names_racing_from_the_fallback_when_the_racecard_is_damaged(
    tmp_path: Path,
) -> None:
    bets = _bets(
        [
            (
                "1",
                "1.500",
                "7",
                "2026-11-14T07:04:37.000Z",
                "-2.0",
                "18:01 Morphettville",
                "Win",
            )
        ]
    )
    store = _store(
        [
            (
                "1.500",
                "7",
                "2026-11-14T07:04:37.000Z",
                "1",
                "-2.00",
                "0.00",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    cache = _seed_disk(tmp_path, bets, store)
    (cache / "racecard.csv").mkdir()

    result = build_market_results_from_disk(tmp_path, now=NOW)
    assert result.feed["nameSource"].tolist() == ["fallback"]
    assert "racecard unreadable" in result.warnings[0]


def test_an_outright_closed_only_by_absence_waits_for_confirmation() -> None:
    # Seen OPEN, then missing from one listMarketBook response: recorded
    # CLOSED by absence, re-checked for 48 hours. Its losing leg's zero
    # commission must not reach the dashboard before then.
    bets = _bets(
        [("1", "1.500", "2", "2026-11-14T08:00:00.000Z", "-3.0", "Open 2026", "Winner")]
    )
    store = _store(
        [
            (
                "1.500",
                "2",
                "2026-11-14T08:00:00.000Z",
                "1",
                "-3.00",
                "0.00",
                "2026-11-14T11:00:00Z",
            )
        ]
    )
    absent = _status(
        [("1.500", "CLOSED", "2026-11-01T00:00:00Z", "2026-11-14T10:00:00Z")],
        source="absent",
    )
    held = _build(bets, store, absent)
    assert held.feed.empty and held.meta["heldStatusUncheckedMarkets"] == 1

    confirmed = absent.assign(closedObservedUtc="2026-11-11T10:00:00Z")
    assert len(_build(bets, store, confirmed).feed) == 1


def test_absence_is_enough_for_a_race_and_for_a_long_finished_market() -> None:
    race = _bets(
        [("1", "1.600", "7", "2026-11-14T08:00:00.000Z", "-2.0", "19:00 Morph", "Win")]
    )
    race_store = _store(
        [
            (
                "1.600",
                "7",
                "2026-11-14T08:00:00.000Z",
                "1",
                "-2.00",
                "0.00",
                "2026-11-14T11:00:00Z",
            )
        ]
    )
    absent_now = [("1.600", "CLOSED", "", "2026-11-14T10:00:00Z")]
    assert len(_build(race, race_store, _status(absent_now, source="absent")).feed) == 1

    # The first-run seed of old untracked outrights: absent because long closed.
    old = _bets(
        [("1", "1.700", "1", "2026-03-01T08:00:00.000Z", "-3.0", "Cup", "Winner")]
    )
    old_store = _store(
        [
            (
                "1.700",
                "1",
                "2026-03-01T08:00:00.000Z",
                "1",
                "-3.00",
                "0.00",
                "2026-09-13T10:00:00Z",
            )
        ]
    )
    seeded = _status([("1.700", "CLOSED", "", "2026-11-14T10:00:00Z")], source="absent")
    assert len(_build(old, old_store, seeded).feed) == 1


def _feed_rows(result) -> pd.DataFrame:
    return result.feed.astype(str)


def test_markets_aged_out_of_the_canonical_are_carried_forward() -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            ),
            (
                "2",
                "1.200",
                "1",
                "2026-11-14T09:00:00.000Z",
                "-4.0",
                "C v D",
                "Correct Score",
            ),
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T10:00:00Z",
            ),
            (
                "1.200",
                "1",
                "2026-11-14T09:00:00.000Z",
                "1",
                "-4.00",
                "0.00",
                "2026-11-14T10:00:00Z",
            ),
        ]
    )
    first = _build(bets, store)
    # 1.100's bets move to the archives; 1.200 is re-settled to a new figure.
    later_bets = _bets(
        [
            (
                "2",
                "1.200",
                "1",
                "2026-11-14T09:00:00.000Z",
                "-5.0",
                "C v D",
                "Correct Score",
            )
        ]
    )
    later_store = store.assign(
        grossProfit=["10.00", "-5.00"], fetchedUtc="2026-11-14T11:00:00Z"
    )
    later = build_market_results(
        later_bets,
        market_status=_closed_for(bets),
        market_commission=later_store,
        racecard=None,
        catalogue=None,
        previous_feed=_feed_rows(first),
        now=NOW,
    )

    by_id = later.feed.set_index("marketId")["netProfit"].to_dict()
    assert by_id == {"1.100": 9.5, "1.200": -5.0}
    assert later.meta["carriedForwardMarkets"] == 1


def test_a_damaged_previous_feed_stops_the_rebuild(tmp_path: Path) -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    _seed_disk(tmp_path, bets, store)
    write_market_results(tmp_path, build_market_results_from_disk(tmp_path, now=NOW))
    (tmp_path / FEED_FILENAME).write_text("tampered\n")

    # Rebuilding without it would silently drop every aged-out market.
    with pytest.raises(ValueError, match="does not match"):
        build_market_results_from_disk(tmp_path, now=NOW)


def test_an_interrupted_write_heals_from_the_previous_generation(
    tmp_path: Path,
) -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    _seed_disk(tmp_path, bets, store)
    write_market_results(tmp_path, build_market_results_from_disk(tmp_path, now=NOW))
    write_market_results(tmp_path, build_market_results_from_disk(tmp_path, now=NOW))
    assert (tmp_path / "market_results.prev.csv").exists()

    # The run died after replacing the CSV and before replacing the meta.
    (tmp_path / FEED_FILENAME).write_text("half-written\n")

    rebuilt = build_market_results_from_disk(tmp_path, now=NOW)
    write_market_results(tmp_path, rebuilt)
    meta = json.loads((tmp_path / META_FILENAME).read_text())
    assert (
        meta["csvSha256"]
        == hashlib.sha256((tmp_path / FEED_FILENAME).read_bytes()).hexdigest()
    )
    assert rebuilt.feed["netProfit"].tolist() == [9.5]


def test_a_backfilled_archive_market_reaches_the_feed_once(
    tmp_path: Path, monkeypatch
) -> None:
    """
    A backfill of old dates writes an ordinary market straight into a yearly
    archive. It has no feed row to carry forward, so the changed archive is
    read; after that it is carried forward without reading the archive.
    """
    from betfair_results_downloader import market_results as mr

    recent = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    archived = _bets(
        [
            (
                "9",
                "1.900",
                "1",
                "2026-01-10T08:00:00.000Z",
                "6.0",
                "E v F",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            ),
            (
                "1.900",
                "1",
                "2026-01-10T08:00:00.000Z",
                "1",
                "6.00",
                "0.30",
                "2026-09-13T10:00:00Z",
            ),
        ]
    )
    _seed_disk(tmp_path, recent, store)
    archived.to_csv(tmp_path / "cleared_orders_archive_2026.csv.gz", index=False)
    # Status rows for both, as the seed would record them.
    save_market_status(
        _closed_for(pd.concat([recent, archived])),
        resolve_status_path(tmp_path / ".cache"),
    )

    first = build_market_results_from_disk(tmp_path, now=NOW)
    assert sorted(first.feed["marketId"]) == ["1.100", "1.900"]
    write_market_results(tmp_path, first)

    def must_not_read(_dir):
        raise AssertionError("unchanged archives must not be re-read")

    monkeypatch.setattr(mr, "_load_archives", must_not_read)
    second = build_market_results_from_disk(tmp_path, now=NOW)
    assert sorted(second.feed["marketId"]) == ["1.100", "1.900"]
    assert second.meta["carriedForwardMarkets"] == 1


def test_an_archived_market_held_back_is_looked_at_again(tmp_path: Path) -> None:
    """
    A backfilled archive market whose commission has not been read yet is
    held back. The archives must be read again on the next build, or the
    market would never reach the feed once its commission arrives.
    """
    recent = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    archived = _bets(
        [
            (
                "9",
                "1.900",
                "1",
                "2026-01-10T08:00:00.000Z",
                "6.0",
                "E v F",
                "Correct Score",
            )
        ]
    )
    recent_row = (
        "1.100",
        "1",
        "2026-11-14T08:00:00.000Z",
        "1",
        "10.00",
        "0.50",
        "2026-11-14T09:00:00Z",
    )
    _seed_disk(tmp_path, recent, _store([recent_row]))
    archived.to_csv(tmp_path / "cleared_orders_archive_2026.csv.gz", index=False)
    save_market_status(
        _closed_for(pd.concat([recent, archived])),
        resolve_status_path(tmp_path / ".cache"),
    )

    first = build_market_results_from_disk(tmp_path, now=NOW)
    assert sorted(first.feed["marketId"]) == ["1.100"]
    assert first.meta["archiveSignature"] is None, "not recorded while one waits"
    write_market_results(tmp_path, first)

    # A later run reads the commission.
    archived_row = (
        "1.900",
        "1",
        "2026-01-10T08:00:00.000Z",
        "1",
        "6.00",
        "0.30",
        "2026-11-15T10:00:00Z",
    )
    save_market_commission(
        _store([recent_row, archived_row]),
        resolve_commission_path(tmp_path / ".cache"),
    )
    second = build_market_results_from_disk(tmp_path, now=NOW)
    assert sorted(second.feed["marketId"]) == ["1.100", "1.900"]
    assert second.meta["archiveSignature"] is not None


def test_an_archived_market_past_commission_reach_does_not_keep_archives_open(
    tmp_path: Path,
) -> None:
    """It can never be completed, so waiting for it would re-read for good."""
    recent = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    old = _bets(
        [
            (
                "9",
                "1.900",
                "1",
                "2025-06-01T08:00:00.000Z",
                "6.0",
                "E v F",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            )
        ]
    )
    _seed_disk(tmp_path, recent, store)
    old.to_csv(tmp_path / "cleared_orders_archive_2025.csv.gz", index=False)
    save_market_status(
        _closed_for(pd.concat([recent, old])),
        resolve_status_path(tmp_path / ".cache"),
    )
    result = build_market_results_from_disk(tmp_path, now=NOW)
    assert sorted(result.feed["marketId"]) == ["1.100"]
    assert result.meta["archiveSignature"] is not None


def test_a_market_older_than_betfairs_commission_reach_is_counted_not_alerted() -> None:
    bets = _bets(
        [
            (
                "1",
                "1.100",
                "1",
                "2025-06-01T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    result = _build(bets, store=_store([]))
    assert result.feed.empty
    assert result.meta["heldCommissionUnreachableMarkets"] == 1
    assert result.meta["heldCommissionUnknownMarkets"] == 0
    assert result.warnings == []


def test_rereading_archives_keeps_carried_rows_and_adds_only_new_markets(
    tmp_path: Path,
) -> None:
    """
    An archive change must not rebuild markets the feed already carries
    (their CLOSED status may have been pruned), only add new ones.
    """
    carried = _bets(
        [
            (
                "1",
                "1.800",
                "1",
                "2025-11-20T08:00:00.000Z",
                "4.0",
                "G v H",
                "Correct Score",
            )
        ]
    )
    backfilled = _bets(
        [("2", "1.900", "2", "2025-10-25T08:00:00.000Z", "6.0", "Open 2025", "Winner")]
    )
    recent = _bets(
        [
            (
                "3",
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "10.0",
                "A v B",
                "Correct Score",
            )
        ]
    )
    store = _store(
        [
            (
                "1.100",
                "1",
                "2026-11-14T08:00:00.000Z",
                "1",
                "10.00",
                "0.50",
                "2026-11-14T09:00:00Z",
            ),
            (
                "1.800",
                "1",
                "2025-11-20T08:00:00.000Z",
                "1",
                "4.00",
                "0.20",
                "2026-09-13T10:00:00Z",
            ),
            (
                "1.900",
                "2",
                "2025-10-25T08:00:00.000Z",
                "1",
                "6.00",
                "0.30",
                "2026-09-13T10:00:00Z",
            ),
        ]
    )
    # The previous feed already carries 1.800 (built while it was current).
    _seed_disk(tmp_path, pd.concat([recent, carried]), store)
    write_market_results(tmp_path, build_market_results_from_disk(tmp_path, now=NOW))

    # Later: 1.800's bets are archived and its status row pruned; a backfill
    # adds 1.900 straight into the archive, also with no status row.
    recent.to_csv(tmp_path / "cleared_orders_cleaned.csv", index=False)
    save_market_status(_closed_for(recent), resolve_status_path(tmp_path / ".cache"))
    pd.concat([carried, backfilled]).to_csv(
        tmp_path / "cleared_orders_archive_2025.csv.gz", index=False
    )

    result = build_market_results_from_disk(tmp_path, now=NOW)
    by_id = result.feed.set_index("marketId")["netProfit"].to_dict()
    assert by_id == {"1.100": 9.5, "1.800": 3.8, "1.900": 5.7}
    assert result.meta["carriedForwardMarkets"] == 1


def test_an_archive_only_outright_under_a_year_old_still_needs_a_status_row() -> None:
    # A shorter canonical_archive_months can archive a still-open outright.
    bets = _bets(
        [("1", "1.950", "2", "2026-06-01T08:00:00.000Z", "6.0", "Open 2026", "Winner")]
    ).assign(_fromArchive="1")
    store = _store(
        [
            (
                "1.950",
                "2",
                "2026-06-01T08:00:00.000Z",
                "1",
                "6.00",
                "0.30",
                "2026-09-13T10:00:00Z",
            )
        ]
    )
    result = _build(bets, store, status=None)
    assert result.feed.empty and result.meta["heldStatusUncheckedMarkets"] == 1


# -----------------------------
# lastDownloadUtc: a rebuild from disk is not a download
# -----------------------------


def _one_market_dir(tmp_path: Path) -> Path:
    bets = _bets(
        [("1", "1.100", "1", "2026-11-14T07:00:00.000Z", "5.0", "A v B", "CS")]
    )
    bets.to_csv(tmp_path / "cleared_orders_cleaned.csv", index=False)
    cache = tmp_path / ".cache"
    save_market_status(_closed_for(bets), resolve_status_path(cache))
    save_market_commission(
        _store(
            [
                (
                    "1.100",
                    "1",
                    "2026-11-14T07:00:00.000Z",
                    "1",
                    "5.00",
                    "0.25",
                    "2026-11-14T08:00:00Z",
                )
            ]
        ),
        resolve_commission_path(cache),
    )
    return tmp_path


def _meta(directory: Path) -> dict:
    return json.loads((directory / META_FILENAME).read_text())


def test_a_run_stamps_the_download_and_a_rebuild_from_disk_carries_it(tmp_path) -> None:
    d = _one_market_dir(tmp_path)
    ran = datetime(2026, 11, 14, 8, 0, tzinfo=timezone.utc)
    write_market_results(
        d, build_market_results_from_disk(d, now=ran), downloaded_at=ran
    )
    assert _meta(d)["lastDownloadUtc"] == "2026-11-14T08:00:00Z"

    # Two days later the downloader has stopped and someone rebuilds by hand.
    later = datetime(2026, 11, 16, 9, 30, tzinfo=timezone.utc)
    write_market_results(d, build_market_results_from_disk(d, now=later))
    meta = _meta(d)
    assert meta["generatedUtc"] == "2026-11-16T09:30:00Z"
    assert meta["lastDownloadUtc"] == "2026-11-14T08:00:00Z", (
        "a rebuild must not make a stopped downloader look fresh"
    )

    # And again: carried through the .prev generation too.
    write_market_results(d, build_market_results_from_disk(d, now=later))
    assert _meta(d)["lastDownloadUtc"] == "2026-11-14T08:00:00Z"


def test_a_feed_written_before_the_stamp_existed_does_not_vouch_for_a_download(
    tmp_path,
) -> None:
    """
    Before the field existed, export-market-results advanced generatedUtc
    too, so an old meta's generatedUtc may itself be a rebuild on a stopped
    installation. Rebuilding again must not record it as a download.
    """
    d = _one_market_dir(tmp_path)
    ran = datetime(2026, 11, 14, 8, 0, tzinfo=timezone.utc)
    write_market_results(
        d, build_market_results_from_disk(d, now=ran), downloaded_at=ran
    )
    old = _meta(d)
    del old["lastDownloadUtc"]  # as every meta on disk was before this change
    (d / META_FILENAME).write_text(json.dumps(old))

    later = datetime(2026, 11, 14, 9, 30, tzinfo=timezone.utc)
    write_market_results(d, build_market_results_from_disk(d, now=later))
    meta = _meta(d)
    assert "lastDownloadUtc" in meta and meta["lastDownloadUtc"] is None

    # The next run settles it.
    write_market_results(
        d, build_market_results_from_disk(d, now=later), downloaded_at=later
    )
    assert _meta(d)["lastDownloadUtc"] == "2026-11-14T09:30:00Z"


def test_a_first_feed_built_from_disk_has_never_been_downloaded(tmp_path) -> None:
    d = _one_market_dir(tmp_path)
    write_market_results(d, build_market_results_from_disk(d, now=NOW))
    meta = _meta(d)
    assert "lastDownloadUtc" in meta and meta["lastDownloadUtc"] is None


def test_the_download_stamp_survives_a_missing_current_meta(tmp_path) -> None:
    """Only the .prev pair is readable: its stamp is still carried forward."""
    d = _one_market_dir(tmp_path)
    ran = datetime(2026, 11, 14, 8, 0, tzinfo=timezone.utc)
    write_market_results(
        d, build_market_results_from_disk(d, now=ran), downloaded_at=ran
    )
    later = datetime(2026, 11, 14, 9, 0, tzinfo=timezone.utc)
    write_market_results(d, build_market_results_from_disk(d, now=later))  # makes .prev
    (d / META_FILENAME).write_text("{not json")
    write_market_results(d, build_market_results_from_disk(d, now=later))
    assert _meta(d)["lastDownloadUtc"] == "2026-11-14T08:00:00Z"


# --- racing countries from the venue store -----------------------------------

ASCOT_STORE = pd.DataFrame(
    [("7", "Ascot", "Ascot"), ("7", "Ascot", "Ascot (AUS)")],
    columns=["eventTypeId", "venue", "track"],
)


def _race(n: int, event: str, settled: str, gross: str, commission: str):
    """One winning or losing horse market: its bet row and its store row."""
    market_id = f"1.{n}"
    bet = (str(n), market_id, "7", settled, gross, event, "Win")
    row = (market_id, "7", settled, "1", gross, commission, "2026-11-14T11:30:00Z")
    return bet, row


def _races(specs: list[tuple]):
    pairs = [_race(n, *spec) for n, spec in enumerate(specs, start=100)]
    return _bets([bet for bet, _ in pairs]), _store([row for _, row in pairs])


# The commission on a 100.00 win at the rate for racing outside Australia;
# Australian racing is charged at a higher one.
ELSEWHERE = ("23:00 Kempton", "2026-11-13T12:05:00.000Z", "100.00", "5.40")
ASCOT_AUS_TIME = ("15:00 Ascot", "2026-11-13T04:05:00.000Z")
ASCOT_UK_TIME = ("01:00 Ascot", "2026-11-13T14:05:00.000Z")
KEMPTON_STORE = pd.DataFrame(
    [("7", "Kempton", "Kempton"), *ASCOT_STORE.itertuples(index=False)],
    columns=["eventTypeId", "venue", "track"],
)


def test_the_venue_store_gives_fallback_names_their_country() -> None:
    bets, store = _races(
        [(*ASCOT_AUS_TIME, "-2.00", "0.00"), (*ASCOT_UK_TIME, "-2.00", "0.00")]
    )

    with_store = _build(bets, store, venue_store=ASCOT_STORE)
    without = _build(bets, store)

    assert with_store.feed["market"].tolist() == [
        "Horse Racing / Ascot (AUS) 13th Nov : Win",
        "Horse Racing / Ascot 14th Nov : Win",
    ]
    assert with_store.meta["unknownCountryMarkets"] == 0
    assert without.meta["unknownCountryMarkets"] == 2
    assert list(with_store.feed.columns) == FEED_COLUMNS, "no helper column leaks"
    assert with_store.warnings == []


def test_commission_at_the_other_countrys_rate_is_reported_once_it_is_a_pattern() -> (
    None
):
    reference = [ELSEWHERE] * 60
    # Called Australian by start time, but charged like everywhere else.
    wrong = [(*ASCOT_AUS_TIME, "100.00", "5.40")] * 4
    right = [(*ASCOT_AUS_TIME, "100.00", "7.20")] * 6 + [
        (*ASCOT_UK_TIME, "100.00", "5.40")
    ] * 6

    bets, store = _races(reference + right + wrong)
    result = _build(bets, store, venue_store=KEMPTON_STORE)

    assert result.warnings == [
        "⚠️ Results feed: 4 of 16 recent markets given a country by start time were "
        "charged commission at the other country's rate; the start-time rule "
        "may no longer hold."
    ]

    bets, store = _races(reference + right + wrong[:3])
    assert _build(bets, store, venue_store=KEMPTON_STORE).warnings == []


def test_a_market_called_uk_but_charged_as_australian_is_a_disagreement_too() -> None:
    wrong = [(*ASCOT_UK_TIME, "100.00", "7.20")] * 4

    bets, store = _races([ELSEWHERE] * 60 + wrong)
    result = _build(bets, store, venue_store=KEMPTON_STORE)

    assert "4 of 4 recent markets given a country by start time" in result.warnings[0]


def test_the_commission_check_leaves_old_markets_and_greyhounds_out() -> None:
    old = ("15:00 Ascot", "2026-08-13T05:05:00.000Z", "100.00", "5.40")
    bets, store = _races([ELSEWHERE] * 60 + [old] * 10)
    assert _build(bets, store, venue_store=KEMPTON_STORE).warnings == []

    # Greyhound rates are no reference for horse racing: with only dogs to
    # compare against there is nothing to judge by.
    dogs = [("23:00 Romford", "2026-11-13T12:05:00.000Z", "100.00", "5.40")] * 60
    bets, store = _races(dogs + [(*ASCOT_AUS_TIME, "100.00", "5.40")] * 10)
    bets.loc[:59, "eventTypeId"] = "4339"
    store.loc[:59, "eventTypeId"] = "4339"
    assert _build(bets, store, venue_store=KEMPTON_STORE).warnings == []


def test_the_commission_check_reads_only_wins_large_enough_to_have_a_rate() -> None:
    reference = [ELSEWHERE] * 60
    # Losers and a 4.00 win say nothing about the rate, whatever was charged.
    unreadable = [(*ASCOT_AUS_TIME, "-2.00", "0.00")] * 5 + [
        (*ASCOT_AUS_TIME, "4.00", "0.22")
    ] * 5

    bets, store = _races(reference + unreadable)

    assert _build(bets, store, venue_store=KEMPTON_STORE).warnings == []


def test_the_commission_check_needs_enough_reference_markets_to_judge() -> None:
    wrong = [(*ASCOT_AUS_TIME, "100.00", "5.40")] * 10

    bets, store = _races([ELSEWHERE] * 10 + wrong)

    assert _build(bets, store, venue_store=KEMPTON_STORE).warnings == []


def test_from_disk_uses_the_venue_store_and_says_when_it_cannot(tmp_path: Path) -> None:
    bets, store = _races([(*ASCOT_AUS_TIME, "-2.00", "0.00")])
    cache = _seed_disk(tmp_path, bets, store)
    ASCOT_STORE.to_csv(cache / "venue_tracks.csv", index=False)

    result = build_market_results_from_disk(tmp_path, now=NOW)
    assert result.feed["market"].tolist() == [
        "Horse Racing / Ascot (AUS) 13th Nov : Win"
    ]
    assert result.warnings == []

    (cache / "venue_tracks.csv").write_text("nothing,useful\n1,2\n", encoding="utf-8")
    result = build_market_results_from_disk(tmp_path, now=NOW)
    assert result.feed["market"].tolist() == [
        "Horse Racing / Ascot (Unknown) 13th Nov : Win"
    ]
    assert "venue store unreadable" in result.warnings[0]


# --- Irish meetings ----------------------------------------------------------

IRISH_STORE = pd.DataFrame(
    [("7", "Kempton", "Kempton"), ("7", "Navan", "Navan")],
    columns=["eventTypeId", "venue", "track"],
)


def _card(rows: list[tuple]) -> pd.DataFrame:
    """(marketId, eventName, venue, countryCode); horse racing."""
    return pd.DataFrame(
        [
            dict.fromkeys(RACECARD_COLUMNS, "")
            | {
                "marketId": market_id,
                "eventTypeId": "7",
                "eventName": event,
                "venue": venue,
                "countryCode": code,
                "marketName": "2m Hrd",
            }
            for market_id, event, venue, code in rows
        ],
        columns=RACECARD_COLUMNS,
    )


def test_irish_meetings_are_tagged_whatever_named_them() -> None:
    bets, store = _races(
        [
            # 100: named by the racecard. 101: a fallback at a venue the
            # store knows. 102: British. 103: a venue never seen, which
            # stays a guess nobody made rather than becoming Irish.
            ("00:30 Thurles", "2026-11-13T13:35:00.000Z", "-2.00", "0.00"),
            ("01:00 Navan", "2026-11-13T14:05:00.000Z", "-2.00", "0.00"),
            ("01:30 Kempton", "2026-11-13T14:35:00.000Z", "-2.00", "0.00"),
            ("02:00 Tramore", "2026-11-13T15:05:00.000Z", "-2.00", "0.00"),
        ]
    )
    racecard = _card([("1.100", "Thurles 13th Nov", "Thurles", "IE")])

    result = _build(bets, store, racecard=racecard, venue_store=IRISH_STORE)

    assert result.feed["market"].tolist() == [
        "Horse Racing / Thurles (IRE) 13th Nov : 2m Hrd",
        "Horse Racing / Navan (IRE) 14th Nov : Win",
        "Horse Racing / Kempton 14th Nov : Win",
        "Horse Racing / Tramore (Unknown) 14th Nov : Win",
    ]
    assert result.feed["nameSource"].tolist() == [
        "racecard",
        "fallback",
        "fallback",
        "fallback",
    ]
    assert result.meta["irishMarkets"] == 2
    assert result.meta["unknownCountryMarkets"] == 1
    assert result.warnings == []


def test_a_row_carried_from_an_older_feed_gets_the_tag_too() -> None:
    bets, store = _races([("00:30 Cork", "2026-11-13T13:35:00.000Z", "-2.00", "0.00")])
    cork = pd.DataFrame(
        [("7", "Cork", "Cork")], columns=["eventTypeId", "venue", "track"]
    )
    first = _build(bets, store, venue_store=cork)
    # A feed written before Irish meetings were tagged held the plain name.
    older = _feed_rows(first).assign(market="Horse Racing / Cork 14th Nov : Win")
    later_bets, later_store = _races([ELSEWHERE])
    later_bets["marketId"] = later_store["marketId"] = "1.900"

    later = build_market_results(
        later_bets,
        market_status=_closed_for(later_bets),
        market_commission=later_store,
        racecard=None,
        catalogue=None,
        previous_feed=older,
        now=NOW,
        venue_store=KEMPTON_STORE,
    )

    assert later.meta["carriedForwardMarkets"] == 1
    assert sorted(later.feed["market"]) == [
        "Horse Racing / Cork (IRE) 14th Nov : Win",
        "Horse Racing / Kempton 13th Nov : Win",
    ]


def test_a_racecard_that_contradicts_the_course_list_warns() -> None:
    bets, store = _races([ELSEWHERE])
    racecard = _card(
        [
            ("1.501", "Newcourse 13th Nov", "Newcourse", "IE"),
            ("1.502", "Naas 13th Nov", "Naas", "GB"),
        ]
    )

    result = _build(bets, store, racecard=racecard, venue_store=KEMPTON_STORE)

    assert len(result.warnings) == 1
    assert "counts as UK (Newcourse)" in result.warnings[0]
    assert "Naas (GB)" in result.warnings[0]


def test_an_empty_feed_still_counts_no_irish_markets() -> None:
    result = _build(_bets([]), _store([]))

    assert len(result.feed) == 0
    assert result.meta["irishMarkets"] == 0
