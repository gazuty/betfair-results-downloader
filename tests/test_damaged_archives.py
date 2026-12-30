"""
A damaged yearly archive is skipped and named, never a traceback.

A ``.csv.gz`` cut short (an interrupted copy, a full disk) raises EOFError
and a damaged stream zlib.error. Neither is an OSError or a ValueError, so
the handlers that named only those two let it through: the DM report died
with a traceback, and so did an Azure publish that touched the archive.
"""

from __future__ import annotations

import gzip
from pathlib import Path

import pandas as pd
import pytest

from betfair_results_downloader.__main__ import main
from betfair_results_downloader.csv_utils import UNREADABLE_FILE_ERRORS
from betfair_results_downloader.downloader_core import _archived_rows_for_markets

ARCHIVE = "cleared_orders_archive_2026.csv.gz"
HEADER = "betId,marketId,eventTypeId,profit,settledDate\n"


def _good_archive_bytes() -> bytes:
    rows = "".join(
        f"{n},1.{n},7,1.0,2026-01-0{1 + n % 9}T10:00:00Z\n" for n in range(2000)
    )
    return gzip.compress((HEADER + rows).encode("utf-8"))


def _truncated() -> bytes:
    return _good_archive_bytes()[:-200]


def _corrupt_stream() -> bytes:
    data = bytearray(_good_archive_bytes())
    for i in range(40, 80):
        data[i] ^= 0xFF
    return bytes(data)


DAMAGE = {
    "truncated": _truncated,
    "corrupt stream": _corrupt_stream,
    "not gzip": lambda: b"plain text, not gzip",
}


@pytest.mark.parametrize("kind", DAMAGE)
def test_each_kind_of_damage_raises_something_the_tuple_names(
    tmp_path: Path, kind: str
) -> None:
    # Holds the claim the constant's comment makes, against real pandas.
    path = tmp_path / ARCHIVE
    path.write_bytes(DAMAGE[kind]())
    with pytest.raises(UNREADABLE_FILE_ERRORS):
        pd.read_csv(path, dtype=str, keep_default_na=False)


def test_a_truncated_archive_is_not_an_oserror_or_valueerror(tmp_path: Path) -> None:
    # The reason the old handlers missed it. If pandas ever wraps this in
    # a ValueError the wider tuple is harmless, and this test says so.
    path = tmp_path / ARCHIVE
    path.write_bytes(_truncated())
    with pytest.raises(EOFError):
        pd.read_csv(path, dtype=str, keep_default_na=False)


@pytest.mark.parametrize("kind", DAMAGE)
def test_the_market_lookup_skips_and_names_a_damaged_archive(
    tmp_path: Path, kind: str
) -> None:
    (tmp_path / ARCHIVE).write_bytes(DAMAGE[kind]())
    good = tmp_path / "cleared_orders_archive_2025.csv.gz"
    good.write_bytes(
        gzip.compress((HEADER + "9,1.5,7,2.0,2025-06-01T10:00:00Z\n").encode())
    )

    skipped: list[str] = []
    hits = _archived_rows_for_markets(tmp_path, {"1.5"}, skipped=skipped)

    assert skipped == [ARCHIVE]
    # The readable archive is still used.
    assert [frame["betId"].tolist() for frame in hits] == [["9"]]


@pytest.mark.parametrize("kind", DAMAGE)
def test_the_report_renders_and_says_which_archive_it_could_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    csv_path = tmp_path / "cleared_orders_cleaned.csv"
    csv_path.write_text(
        HEADER + "1,1.100,7,12.5,2026-06-06T00:30:00Z\n", encoding="utf-8"
    )
    (tmp_path / ARCHIVE).write_bytes(DAMAGE[kind]())

    exit_code = main(
        ["dm-report", "--csv", str(csv_path), "--at", "2026-06-06T21:00:00+10:00"]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert (
        f"⚠️ Could not read {ARCHIVE} — Year to date and Pending may be understated"
        in out
    )
    # The rest of the report is intact.
    assert "net $12.50" in out


def test_a_report_with_readable_archives_carries_no_such_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    csv_path = tmp_path / "cleared_orders_cleaned.csv"
    csv_path.write_text(
        HEADER + "1,1.100,7,12.5,2026-06-06T00:30:00Z\n", encoding="utf-8"
    )
    (tmp_path / ARCHIVE).write_bytes(_good_archive_bytes())

    assert (
        main(["dm-report", "--csv", str(csv_path), "--at", "2026-06-06T21:00:00+10:00"])
        == 0
    )
    assert "Could not read" not in capsys.readouterr().out
