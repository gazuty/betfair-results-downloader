"""
The canonical CSV round-trip, at a realistic shape.

Everything else in this suite exercises the CSV path at one to three rows and
three or four columns. The interactions that can destroy the real, very large
file -- schema union and reindex, dedupe across a merge, the snapshot written
from the trimmed frame -- only appear once the frame has the real 39 columns
and mixed dtypes, and only once the pipeline has run over the same file more
than once.
"""

from __future__ import annotations

import pandas as pd
import pytest
from conftest import CANONICAL_COLUMNS, make_cleared_orders

from betfair_results_downloader.downloader_core import write_csv_outputs


def _canonical(results_dir):
    return results_dir / "cleared_orders_cleaned.csv"


def _write(df, results_dir):
    """
    archive_months=0 disables archival deliberately.

    These tests are about the merge, not the archive, and the fixture uses
    fixed 2026 dates: with the 12-month default they would start moving rows
    to archive files once the wall clock passed June 2027 and fail with no
    product regression. Archival has its own tests.
    """
    return write_csv_outputs(df_co=df, results_csv_dir=results_dir, archive_months=0)


def test_first_write_preserves_every_row_and_column(results_dir) -> None:
    df = make_cleared_orders(500)

    _write(df, results_dir)

    written = pd.read_csv(_canonical(results_dir), dtype=str, keep_default_na=False)
    assert len(written) == 500
    assert set(written.columns) == set(CANONICAL_COLUMNS)


def test_second_run_merges_without_losing_rows(results_dir) -> None:
    """
    Two runs in sequence, with the overlap the 2h re-download window creates.
    A dedupe regression here silently rewrites the system of record.
    """
    first = make_cleared_orders(500, first_bet_id=1)
    _write(first, results_dir)

    # 100 rows of overlap, 400 genuinely new -- the real shape of a run.
    second = make_cleared_orders(500, first_bet_id=401, seed=99)
    _write(second, results_dir)

    written = pd.read_csv(_canonical(results_dir), dtype=str, keep_default_na=False)
    ids = written["betId"].astype(int)

    assert len(written) == 900, "500 + 500 with 100 overlapping"
    assert ids.is_unique, "the merge must not duplicate a betId"
    assert set(ids) == set(range(1, 901))


def test_repeated_identical_run_is_idempotent(results_dir) -> None:
    df = make_cleared_orders(200)

    _write(df, results_dir)
    first = _canonical(results_dir).read_text(encoding="utf-8")
    _write(df, results_dir)
    second = _canonical(results_dir).read_text(encoding="utf-8")

    assert first == second, "re-running the same window must change nothing"


def test_snapshot_matches_the_canonical(results_dir) -> None:
    df = make_cleared_orders(300)

    result = _write(df, results_dir)

    canonical = pd.read_csv(_canonical(results_dir), dtype=str, keep_default_na=False)
    snapshot = pd.read_csv(result.snapshot_path, dtype=str, keep_default_na=False)

    assert len(snapshot) == len(canonical)
    assert set(snapshot.columns) == set(canonical.columns)


def test_snapshot_values_match_the_canonical(results_dir) -> None:
    """
    Shape alone would pass even if every value differed -- so compare
    contents. The snapshot is the recovery copy; a snapshot that does not
    match the file it snapshots is not a backup.
    """
    df = make_cleared_orders(300)

    result = _write(df, results_dir)

    canonical = pd.read_csv(_canonical(results_dir), dtype=str, keep_default_na=False)
    snapshot = pd.read_csv(result.snapshot_path, dtype=str, keep_default_na=False)

    cols = sorted(canonical.columns)
    left = canonical[cols].sort_values("betId").reset_index(drop=True)
    right = snapshot[cols].sort_values("betId").reset_index(drop=True)
    pd.testing.assert_frame_equal(left, right)


def test_numeric_columns_survive_the_round_trip(results_dir) -> None:
    df = make_cleared_orders(200)
    expected = df.set_index("betId")["profit"].round(2).to_dict()

    _write(df, results_dir)
    _write(make_cleared_orders(50, first_bet_id=500, seed=7), results_dir)

    written = pd.read_csv(_canonical(results_dir))
    got = written.set_index("betId")["profit"].round(2).to_dict()

    for bet_id, profit in expected.items():
        assert got[bet_id] == pytest.approx(profit), f"profit drifted for {bet_id}"


def test_market_ids_are_not_truncated_by_the_round_trip(results_dir) -> None:
    """
    Betfair market IDs are '1.' plus nine digits. A float round-trip destroys
    any trailing zero, which breaks string joins against the catalogue cache.
    """
    df = make_cleared_orders(500)
    expected = dict(
        zip(df["betId"].astype(str), df["marketId"].astype(str), strict=True)
    )

    _write(df, results_dir)
    # A second run re-reads and rewrites every existing row.
    _write(make_cleared_orders(50, first_bet_id=900, seed=3), results_dir)

    written = pd.read_csv(_canonical(results_dir), dtype=str, keep_default_na=False)
    got = dict(
        zip(written["betId"].astype(str), written["marketId"].astype(str), strict=True)
    )

    # Guard the xfail: a row missing for any other reason (archival, a merge
    # bug) would also make the check below fail, and strict=True would then
    # keep passing after the actual defect is fixed.
    missing = set(expected) - set(got)
    assert not missing, f"{len(missing)} rows absent for reasons unrelated to dtype"

    damaged = {k: (v, got[k]) for k, v in expected.items() if got.get(k) != v}
    assert not damaged, (
        f"{len(damaged)} market IDs changed, e.g. {list(damaged.items())[:3]}"
    )


def test_snapshot_is_byte_identical_to_the_canonical(results_dir) -> None:
    """
    The snapshot is a copy, so it should be the canonical's bytes -- not a
    second serialisation of the frame, which round-trips through dtype
    inference and quietly changes values.
    """
    import gzip

    result = _write(make_cleared_orders(200), results_dir)

    canonical_bytes = _canonical(results_dir).read_bytes()
    with gzip.open(result.snapshot_path, "rb") as fh:
        snapshot_bytes = fh.read()

    assert snapshot_bytes == canonical_bytes


def test_update_csv_returns_the_frame_it_wrote(tmp_path) -> None:
    """
    The frame is returned so callers need not read back the file just
    written; that reload costs seconds per run on a large canonical.
    """
    from betfair_results_downloader.csv_utils import update_csv_with_new_data

    path = tmp_path / "cleared_orders_cleaned.csv"
    df = make_cleared_orders(50)

    returned_path, returned_frame = update_csv_with_new_data(path, df)

    assert returned_path == path
    on_disk = pd.read_csv(path)
    assert len(returned_frame) == len(on_disk) == 50
    assert set(returned_frame.columns) == set(on_disk.columns)


def test_mixed_iso_renderings_all_parse() -> None:
    """
    Both ISO-8601 renderings of the same instant must parse. Without
    format="ISO8601", pandas infers the format from the first row and coerces
    every other rendering to NaT -- which for the report would mean silently
    dropping rows and posting a confident $0.00.
    """
    from betfair_results_downloader.reporting.schema import _to_utc_datetime

    series = pd.Series(
        [
            "2026-07-13 04:58:46+00:00",
            "2026-07-13T04:58:46Z",
            "2026-07-13T04:58:46.000Z",
        ]
    )

    parsed = _to_utc_datetime(series)

    assert parsed.notna().all(), "every rendering must parse, not just the first"
    assert parsed.nunique() == 1, "they are the same instant"
