"""
Shared fixtures, and a realistic canonical.

The suite otherwise exercises the CSV pipeline at one to three rows with
three or four columns. The artefact the system actually protects is ~1M rows
across 39 mixed-dtype columns, and the dedupe/reindex/archive interaction
only bites at that shape -- so the fixtures here reproduce the real schema.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from betfair_results_downloader import azure_common
from betfair_results_downloader.scheduler import runner
from betfair_results_downloader.scheduler.installers import launchd

# The checkout the suite runs from. On the machine that runs the jobs this is
# the live installation, and its outputs/ is the scheduler's real record.
REAL_REPO_ROOT = Path(__file__).resolve().parents[1]
_REAL_RUN_HISTORY = REAL_REPO_ROOT / "outputs" / "run_history.jsonl"

# The real canonical header, in file order.
CANONICAL_COLUMNS = [
    "Win",
    "betCount",
    "betId",
    "betOutcome",
    "comp_competitionId",
    "comp_competitionName",
    "customerOrderRef",
    "customerStrategyRef",
    "desc_bettingType",
    "desc_marketType",
    "desc_turnInPlayEnabled",
    "eventId",
    "eventTypeId",
    "evt_countryCode",
    "evt_eventId",
    "evt_eventName",
    "evt_openDate",
    "evt_timezone",
    "evt_venue",
    "handicap",
    "lastMatchedDate",
    "marketId",
    "market_type",
    "mkt_marketName",
    "mkt_marketStartTime",
    "orderType",
    "persistenceType",
    "placedDate",
    "placedDateOnly",
    "placedTimeOnly",
    "priceMatched",
    "priceReduced",
    "priceRequested",
    "profit",
    "runner_name",
    "selectionId",
    "settledDate",
    "side",
    "sizeSettled",
]

HORSES = 7
GREYHOUNDS = 4339


def _market_id(rng: random.Random) -> str:
    """
    Betfair market IDs are '1.' plus nine digits, and roughly one in ten ends
    in a zero -- which is exactly the digit a float round-trip destroys.
    """
    return "1." + "".join(str(rng.randint(0, 9)) for _ in range(9))


def make_cleared_orders(
    rows: int = 500,
    *,
    start: datetime | None = None,
    seed: int = 20260830,
    first_bet_id: int = 1,
) -> pd.DataFrame:
    """Build a frame with the real schema, dtypes and awkward values."""
    rng = random.Random(seed)
    start = start or datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)

    records = []
    for i in range(rows):
        settled = start + timedelta(minutes=17 * i)
        placed = settled - timedelta(hours=2)
        event_type = HORSES if i % 3 else GREYHOUNDS
        records.append(
            {
                "Win": rng.choice([0, 1]),
                "betCount": rng.randint(1, 4),
                "betId": first_bet_id + i,
                "betOutcome": rng.choice(["WON", "LOST"]),
                "comp_competitionId": rng.choice(["", "12345678"]),
                "comp_competitionName": rng.choice(["", "Race Series"]),
                "customerOrderRef": "",
                "customerStrategyRef": rng.choice(["", "strat-a"]),
                "desc_bettingType": "ODDS",
                "desc_marketType": rng.choice(["WIN", "PLACE"]),
                "desc_turnInPlayEnabled": rng.choice([True, False]),
                "eventId": str(rng.randint(30000000, 39999999)),
                "eventTypeId": event_type,
                "evt_countryCode": rng.choice(["AU", "GB", ""]),
                "evt_eventId": str(rng.randint(30000000, 39999999)),
                "evt_eventName": rng.choice(["Randwick", "Ascot (AUS)", ""]),
                "evt_openDate": settled.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "evt_timezone": "Australia/Sydney",
                "evt_venue": rng.choice(["Randwick", "", "The Meadows"]),
                "handicap": 0.0,
                "lastMatchedDate": settled.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "marketId": _market_id(rng),
                "market_type": rng.choice(["WIN", "PLACE"]),
                "mkt_marketName": rng.choice(["R1 1200m", "", "R7 Final"]),
                "mkt_marketStartTime": settled.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "orderType": "LIMIT",
                "persistenceType": "LAPSE",
                "placedDate": placed.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "placedDateOnly": placed.date().isoformat(),
                "placedTimeOnly": placed.time().isoformat(),
                "priceMatched": round(rng.uniform(1.5, 20.0), 2),
                "priceReduced": rng.choice([True, False]),
                "priceRequested": round(rng.uniform(1.5, 20.0), 2),
                "profit": round(rng.uniform(-50, 50), 2),
                "runner_name": rng.choice(["Fast Horse", "5. Quick Dog", ""]),
                "selectionId": rng.randint(1000000, 99999999),
                "settledDate": settled.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "side": rng.choice(["BACK", "LAY"]),
                "sizeSettled": round(rng.uniform(1, 100), 2),
            }
        )

    return pd.DataFrame.from_records(records, columns=CANONICAL_COLUMNS)


@pytest.fixture
def cleared_orders() -> pd.DataFrame:
    return make_cleared_orders()


@pytest.fixture
def results_dir(tmp_path):
    d = tmp_path / "Results Database"
    d.mkdir()
    return d


@pytest.fixture(autouse=True)
def _no_host_openssl_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Keep the machine's OpenSSL out of every test.

    A plist built on a Mac with Homebrew's OpenSSL 3 carries an environment
    entry that one built in CI does not, and the driver's OpenSSL failure is
    remembered for the life of the process. Tests that are about either set
    them explicitly.
    """
    monkeypatch.setattr(launchd, "OPENSSL3_LIB_DIR_BY_MACHINE", {})
    # The setting a guarded job runs with changes the failure hint.
    monkeypatch.delenv("DYLD_LIBRARY_PATH", raising=False)
    monkeypatch.setattr(azure_common, "_openssl_load_failed", False)


@pytest.fixture(autouse=True)
def _no_real_log_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """
    Give every test a temporary directory as the scheduler's default log
    directory, in place of the checkout's own ``outputs/``.

    The log directory defaults to ``<repo root>/outputs``, and a run that
    cannot load its configuration records itself there because it has no
    configuration to say otherwise. Run from the checkout the jobs use, a
    test of that path wrote "failed" rows into the real run history, which
    the hourly retry counts (36 rows on 29 Nov 2026, enough to stop it).
    The stand-in directory is made only when a test asks for it.

    This covers ``runner._resolve_repo_root`` only. The ``schedule``
    subcommands and the credentials path work the root out for themselves;
    their tests use a fake installer and a patched loader.
    """
    made: list[Path] = []

    def stand_in_root() -> Path:
        if not made:
            made.append(tmp_path_factory.mktemp("repo_root"))
        return made[0]

    monkeypatch.setattr(runner, "_resolve_repo_root", stand_in_root)


@pytest.fixture(autouse=True, scope="session")
def _suite_leaves_no_run_history() -> Iterator[None]:
    """
    Fail the session if it created a run history in the checkout.

    Only a checkout that had none at the start can be judged: CI and a
    worktree. Where the scheduler is live the file exists and changes under
    its own jobs, so a comparison there would fail for the wrong reason.
    """
    existed = _REAL_RUN_HISTORY.exists()
    yield
    # Not a bare assert: under ``python -O`` that would check nothing.
    if not existed and _REAL_RUN_HISTORY.exists():
        pytest.fail(
            f"the test suite wrote {_REAL_RUN_HISTORY}; a test reached the "
            f"checkout's own outputs/ instead of a temporary directory"
        )
