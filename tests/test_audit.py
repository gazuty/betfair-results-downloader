import csv
from datetime import datetime, timezone
from pathlib import Path

from betfair_results_downloader.audit import compute_missing_settled_dates


def test_audit_missing_dates_simple(tmp_path: Path) -> None:
    csv_path = tmp_path / "cleared_orders_cleaned.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["settledDate"])
        writer.writeheader()
        writer.writerow({"settledDate": "2026-01-01T00:00:00Z"})
        writer.writerow({"settledDate": "2026-01-03T00:00:00Z"})

    # now_utc pinned to the last day with data. Previously this passed None
    # and relied on the real clock: the audit clamped its scan to the newest
    # row, so "today" never mattered. It does now, and a test whose result
    # changes with the wall clock is not a test.
    summary = compute_missing_settled_dates(
        csv_path,
        max_ranges=10,
        window_days=None,
        now_utc=datetime(2026, 1, 3, 12, 0, tzinfo=timezone.utc),
    )

    assert summary["earliest"] == "2026-01-01"
    assert summary["latest"] == "2026-01-03"
    assert summary["num_missing"] == 1
    assert summary["missing_ranges"] == [
        {"start": "2026-01-02", "end": "2026-01-02", "days": 1}
    ]


def test_audit_missing_dates_real_gap_jan_2026(tmp_path: Path) -> None:
    csv_path = tmp_path / "cleared_orders_cleaned.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["settledDate"])
        writer.writeheader()
        writer.writerow({"settledDate": "2026-01-19T00:00:00Z"})
        writer.writerow({"settledDate": "2026-01-25T00:00:00Z"})
        writer.writerow({"settledDate": "2026-01-26T00:00:00Z"})

    now_utc = datetime(2026, 1, 26, 12, 0, tzinfo=timezone.utc)
    summary = compute_missing_settled_dates(
        csv_path,
        window_days=90,
        now_utc=now_utc,
    )

    assert summary["num_missing"] == 5
    assert summary["missing_ranges"] == [
        {"start": "2026-01-20", "end": "2026-01-24", "days": 5}
    ]
    assert summary["latest"] == "2026-01-26"
    assert summary["today"] == "2026-01-26"


def _canonical(tmp_path: Path, days: list[str]) -> Path:
    csv_path = tmp_path / "cleared_orders_cleaned.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["settledDate"])
        writer.writeheader()
        for day in days:
            writer.writerow({"settledDate": f"{day}T10:00:00Z"})
    return csv_path


NOW = datetime(2026, 3, 11, 12, 0, tzinfo=timezone.utc)


def test_a_gap_at_the_start_of_the_window_is_reported(tmp_path: Path) -> None:
    # Data runs from January; the 10-day window opens on 1 March with five
    # empty days. The scan used to start at the first day WITH data inside
    # the window, so these five were never looked at.
    csv_path = _canonical(
        tmp_path,
        [
            "2026-01-05",
            "2026-03-06",
            "2026-03-07",
            "2026-03-08",
            "2026-03-09",
            "2026-03-10",
        ],
    )

    summary = compute_missing_settled_dates(csv_path, window_days=10, now_utc=NOW)

    assert summary["missing_ranges"] == [
        {"start": "2026-03-01", "end": "2026-03-05", "days": 5}
    ]


def test_an_empty_window_is_all_missing_not_no_gaps(tmp_path: Path) -> None:
    csv_path = _canonical(tmp_path, ["2026-01-05"])

    summary = compute_missing_settled_dates(csv_path, window_days=10, now_utc=NOW)

    assert summary["num_missing"] == 10
    assert summary["missing_ranges"] == [
        {"start": "2026-03-01", "end": "2026-03-10", "days": 10}
    ]


def test_days_before_the_first_row_are_not_gaps(tmp_path: Path) -> None:
    # A new installation: nothing before the first bet can be missing.
    csv_path = _canonical(tmp_path, ["2026-03-08", "2026-03-09", "2026-03-10"])

    summary = compute_missing_settled_dates(csv_path, window_days=90, now_utc=NOW)

    assert summary["num_missing"] == 0
    assert summary["missing_ranges"] == []


def test_ranges_beyond_the_limit_are_counted_not_dropped(tmp_path: Path) -> None:
    every_other_day = [f"2026-02-{day:02d}" for day in range(1, 29, 2)]
    csv_path = _canonical(tmp_path, [*every_other_day, "2026-03-10"])

    summary = compute_missing_settled_dates(
        csv_path, window_days=60, max_ranges=3, now_utc=NOW
    )

    assert len(summary["missing_ranges"]) == 3
    assert summary["ranges_omitted"] == 11
    # num_missing still counts every day, listed or not.
    assert summary["num_missing"] == 13 + 10


def test_a_missing_canonical_says_so(tmp_path: Path) -> None:
    summary = compute_missing_settled_dates(tmp_path / "absent.csv", now_utc=NOW)

    assert summary["message"] == "Canonical CSV not found."


# --- the command -----------------------------------------------------------


def _audit(monkeypatch, tmp_path: Path, argv: list[str]) -> int:
    from betfair_results_downloader.__main__ import main
    from betfair_results_downloader.config import ScheduleConfig

    monkeypatch.setattr(
        "betfair_results_downloader.__main__._load_creds_and_schedule",
        lambda validate=False: (
            {"paths": {"results_csv_dir": str(tmp_path)}},
            ScheduleConfig(),
        ),
    )
    return main(argv)


def test_audit_without_a_canonical_exits_1(tmp_path: Path, monkeypatch, capsys) -> None:
    # It printed "Canonical CSV not found." and exited 0, which a script
    # reads as a clean audit.
    assert _audit(monkeypatch, tmp_path, ["audit"]) == 1
    assert "Canonical CSV not found." in capsys.readouterr().out


def test_audit_of_a_canonical_with_no_readable_dates_exits_1(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    (tmp_path / "cleared_orders_cleaned.csv").write_text(
        "betId,settledDate\n1,not a date\n", encoding="utf-8"
    )
    assert _audit(monkeypatch, tmp_path, ["audit"]) == 1
    assert "No settledDate values found." in capsys.readouterr().out


def test_audit_prints_a_backfill_command_that_can_be_run(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from datetime import timedelta

    today = datetime.now(timezone.utc).date()
    days = [today - timedelta(days=n) for n in (9, 8, 4, 3, 2, 1)]
    _canonical(tmp_path, [d.isoformat() for d in days])

    assert _audit(monkeypatch, tmp_path, ["audit", "--window", "30"]) == 0

    out = capsys.readouterr().out
    start, end = today - timedelta(days=7), today - timedelta(days=5)
    assert f"  - {start} .. {end} (3 day(s))" in out
    assert f"betfair-results backfill --from {start} --to {end}" in out
    assert "--from ... --to ..." not in out
