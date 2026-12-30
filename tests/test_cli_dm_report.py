from __future__ import annotations

from betfair_results_downloader.__main__ import main
from betfair_results_downloader.reporting.daily_dm_report import (
    resolve_default_results_csv,
)


def test_cli_dm_report_renders_from_discovered_results_csv(
    tmp_path, capsys, monkeypatch
) -> None:
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    csv_path = results_dir / "cleared_orders_cleaned.csv"
    csv_path.write_text(
        "betId,eventTypeId,profit,settledDate\n"
        "1,7,12.5,2026-06-06T00:30:00Z\n"
        "2,4339,-2.0,2026-06-03T10:00:00Z\n",
        encoding="utf-8",
    )

    def fake_loader():
        return ({"paths": {"results_csv_dir": str(results_dir)}}, None)

    monkeypatch.setattr(
        "betfair_results_downloader.__main__._load_creds_and_schedule", fake_loader
    )

    exit_code = main(
        [
            "dm-report",
            "--csv",
            str(csv_path),
            "--at",
            "2026-06-06T21:00:00+10:00",
        ]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "*Betfair results* · " in out
    assert "Saturday 6 June, 9:00 PM" in out
    assert "• *Total: net $10.50* (gross $10.50, commission $0.00 · 0.0%)" in out


def test_resolve_default_results_csv_prefers_exact_canonical_filename(tmp_path) -> None:
    results_dir = tmp_path / "results"
    results_dir.mkdir()
    dated = results_dir / "cleared_orders_cleaned_2026-06-05.csv"
    dated.write_text("betId,eventTypeId,profit,settledDate\n", encoding="utf-8")
    canonical = results_dir / "cleared_orders_cleaned.csv"
    canonical.write_text("betId,eventTypeId,profit,settledDate\n", encoding="utf-8")

    chosen = resolve_default_results_csv(str(results_dir))

    assert chosen == canonical


def test_cli_dm_report_reads_the_status_file_beside_the_csv(tmp_path, capsys) -> None:
    """
    The pipeline writes market_settlement_status.csv under .cache next to the
    canonical; dm-report must pick it up from --csv's directory so a pending
    outright is held back exactly as it is for the default results dir.
    """
    results_dir = tmp_path / "results"
    (results_dir / ".cache").mkdir(parents=True)
    csv_path = results_dir / "cleared_orders_cleaned.csv"
    csv_path.write_text(
        "betId,marketId,eventTypeId,profit,settledDate\n"
        "1,1.100,7,12.5,2026-06-06T00:30:00Z\n"
        "2,1.200,2,7.25,2026-06-06T01:33:27Z\n",
        encoding="utf-8",
    )
    (results_dir / ".cache" / "market_settlement_status.csv").write_text(
        "marketId,status,activeRunners,source,checkedUtc,firstPendingUtc,closedObservedUtc\n"
        "1.100,CLOSED,0,book,2026-06-06T05:00:00Z,,2026-06-06T05:00:00Z\n"
        "1.200,OPEN,22,book,2026-06-06T05:00:00Z,2026-06-06T05:00:00Z,\n",
        encoding="utf-8",
    )

    # --csv is self-sufficient: no credentials are read on this path.
    exit_code = main(
        ["dm-report", "--csv", str(csv_path), "--at", "2026-06-06T21:00:00+10:00"]
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "• *Total: net $12.50* (gross $12.50, commission $0.00 · n/a)" in out
    assert "• Tennis" not in out
    assert "• 1 market, $7.25 settled so far" in out


def test_at_accepts_a_trailing_z_on_every_supported_python(tmp_path, capsys) -> None:
    """
    ``datetime.fromisoformat`` reads "Z" only from Python 3.11; on 3.10 the
    spelling the feed itself uses was refused as an invalid --at. Both
    spellings of the same instant must give the same report.
    """
    csv_path = tmp_path / "cleared_orders_cleaned.csv"
    csv_path.write_text(
        "betId,marketId,eventTypeId,profit,settledDate\n"
        "1,1.100,7,12.5,2026-06-06T00:30:00Z\n",
        encoding="utf-8",
    )

    assert (
        main(["dm-report", "--csv", str(csv_path), "--at", "2026-06-06T11:00:00Z"]) == 0
    )
    with_z = capsys.readouterr().out
    assert (
        main(["dm-report", "--csv", str(csv_path), "--at", "2026-06-06T11:00:00+00:00"])
        == 0
    )
    assert with_z == capsys.readouterr().out
    assert "FAIL" not in with_z
