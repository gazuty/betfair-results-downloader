"""
Catalogue enrichment degrades in the open.

It is a supplementary step: a failure keeps the downloaded rows. But the
rows are then stored without names, so the run must say so on its message
(which reaches Slack), and a cache damaged by an interrupted write must
repair itself instead of disabling the step until someone deletes a file.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from betfair_results_downloader import downloader_core
from betfair_results_downloader.config import ScheduleConfig
from betfair_results_downloader.downloader_core import (
    CsvWriteResult,
    DownloadResult,
    EnrichResult,
    enrich_with_market_catalogue,
)
from betfair_results_downloader.scheduler import runner
from betfair_results_downloader.scheduler.runner import _run_pipeline

CACHE_NAME = "market_catalogue_event_cache.csv"
FROM_DT = datetime(2026, 6, 6, 17, 30, tzinfo=timezone.utc)
TO_DT = datetime(2026, 6, 6, 19, 30, tzinfo=timezone.utc)


def _orders() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "betId": ["1", "2"],
            "eventTypeId": ["7", "7"],
            "marketId": ["1.100", "1.200"],
            "profit": ["5.0", "-2.0"],
            "placedDate": ["2026-06-06T17:45:00Z", "2026-06-06T17:45:00Z"],
            "settledDate": ["2026-06-06T18:00:00Z", "2026-06-06T18:05:00Z"],
        }
    )


def _catalogue(market_id: str) -> SimpleNamespace:
    return SimpleNamespace(
        market_id=market_id,
        market_name="Win",
        market_start_time=datetime(2026, 6, 6, 17, 50, tzinfo=timezone.utc),
        total_matched=0.0,
        event=SimpleNamespace(
            id="30000001",
            name="Sometrack 6th Jun",
            country_code="AU",
            timezone="Australia/Sydney",
            venue="Sometrack",
            open_date=datetime(2026, 6, 6, 3, 0, tzinfo=timezone.utc),
        ),
        event_type=SimpleNamespace(id="7", name="Horse Racing"),
        competition=None,
        description=None,
    )


def _enrich(tmp_path: Path, catalogues: object) -> tuple[pd.DataFrame, EnrichResult]:
    client = MagicMock()
    with patch.object(
        downloader_core, "_call_list_market_catalogue", side_effect=catalogues
    ):
        return enrich_with_market_catalogue(
            df_co=_orders(),
            betfair={},
            cache_dir=tmp_path,
            sleep_seconds=0,
            api_client=client,
        )


def _both(*, trading: object, market_ids: list[str]) -> list[SimpleNamespace]:
    return [_catalogue(m) for m in market_ids]


def test_a_clean_enrichment_reports_no_problem(tmp_path: Path) -> None:
    _df, result = _enrich(tmp_path, _both)

    assert result.problem == ""
    cache = pd.read_csv(tmp_path / CACHE_NAME, dtype=str)
    assert sorted(cache["marketId"]) == ["1.100", "1.200"]
    # The atomic write leaves no temporary file behind.
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    "torn",
    [
        b"",  # truncated to nothing
        b'marketId,mkt_name\n1.100,"Win',  # cut inside a quoted field
        b"\xff\xfe\x00not text",
        b"something,else\n1,2\n",  # readable, but not this cache
    ],
)
def test_a_torn_cache_is_rebuilt_and_reported(tmp_path: Path, torn: bytes) -> None:
    # It used to raise out of the step: every later run went without names
    # until the file was deleted by hand, with only a log line to say so.
    (tmp_path / CACHE_NAME).write_bytes(torn)

    _df, result = _enrich(tmp_path, _both)

    assert "is being rebuilt" in result.problem
    cache = pd.read_csv(tmp_path / CACHE_NAME, dtype=str)
    assert sorted(cache["marketId"]) == ["1.100", "1.200"]

    # The next run reads the rebuilt cache and has nothing to report.
    _df, again = _enrich(tmp_path, _both)
    assert again.problem == ""
    assert again.cache_hits == 2


def test_a_fetch_that_stops_early_is_a_problem_not_only_a_message(
    tmp_path: Path,
) -> None:
    _df, result = _enrich(tmp_path, RuntimeError("catalogue down"))

    assert "catalogue fetch stopped early (RuntimeError: catalogue down)" in (
        result.problem
    )


def test_a_failed_cache_write_keeps_the_old_cache(tmp_path: Path) -> None:
    _enrich(tmp_path, _both)
    before = (tmp_path / CACHE_NAME).read_bytes()

    with (
        patch.object(pd.DataFrame, "to_csv", side_effect=OSError("disk full")),
        pytest.raises(OSError, match="disk full"),
    ):
        downloader_core._write_csv_atomically(_orders(), tmp_path / CACHE_NAME)

    assert (tmp_path / CACHE_NAME).read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


# --- wiring: the problem reaches the run message ---------------------------


def _creds(tmp_path: Path) -> dict:
    return {
        "betfair": {"username": "u", "password": "p", "app_key": "k"},
        "user": {"enable_azure_sql": False, "dry_run": True},
        "paths": {"results_csv_dir": str(tmp_path)},
    }


def _run(tmp_path: Path, enrichment: object) -> runner.RunResult:
    df = _orders()
    csvr = CsvWriteResult(
        canonical_path=tmp_path / "cleared_orders_cleaned.csv",
        snapshot_path=tmp_path / "snap.csv.gz",
        rows_in_canonical=len(df),
        message="ok",
        df_canonical=df,
    )
    core = "betfair_results_downloader.downloader_core"
    with (
        patch.object(runner, "build_api_client", return_value=MagicMock()),
        patch(
            f"{core}.fetch_cleared_orders_df_range",
            return_value=DownloadResult(
                attempted=True, rows_downloaded=len(df), message="ok", df_co=df
            ),
        ),
        patch(f"{core}.enrich_with_market_catalogue", side_effect=enrichment),
        patch(f"{core}.write_csv_outputs", return_value=csvr) as write,
        patch.object(runner, "_refresh_market_status", return_value=None),
        patch.object(runner, "_refresh_market_commission", return_value=None),
        patch.object(runner, "_refresh_racecard", return_value=None),
        patch.object(runner, "_publish_market_results", return_value=([], True)),
        patch.object(runner, "_back_up", return_value=None),
    ):
        result = _run_pipeline(_creds(tmp_path), ScheduleConfig(), FROM_DT, TO_DT)
        # Whatever enrichment did, the downloaded rows are still written.
        assert len(write.call_args.kwargs["df_co"]) == len(df)
    return result


def _result(problem: str = "") -> EnrichResult:
    return EnrichResult(
        attempted=True,
        markets_requested=2,
        markets_returned=2,
        message="ok",
        problem=problem,
    )


def test_a_clean_run_carries_no_enrichment_warning(tmp_path: Path) -> None:
    result = _run(tmp_path, lambda **_kw: (_orders(), _result()))

    assert result.status == "success"
    assert "⚠️" not in result.message


def test_an_enrichment_problem_is_on_the_run_message(tmp_path: Path) -> None:
    problem = "catalogue fetch stopped early (RuntimeError: catalogue down)"
    result = _run(tmp_path, lambda **_kw: (_orders(), _result(problem)))

    # Still a success: the bets are stored. But said where it is read.
    assert result.ok and result.status == "success"
    assert "⚠️ Some of this run's rows were stored without catalogue names" in (
        result.message
    )
    assert problem in result.message


def test_an_enrichment_exception_is_on_the_run_message(tmp_path: Path) -> None:
    result = _run(tmp_path, RuntimeError("no such column"))

    assert result.ok and result.status == "success"
    assert "catalogue step failed (RuntimeError: no such column)" in result.message
