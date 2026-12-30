"""CLI surface of ``racecard``, ``export-market-results`` and the racecard job install."""

from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from betfair_results_downloader.__main__ import main
from betfair_results_downloader.config import ScheduleConfig
from betfair_results_downloader.market_results import FEED_FILENAME, META_FILENAME
from betfair_results_downloader.racecard import RacecardResult
from betfair_results_downloader.scheduler.installers import launchd


def _creds(tmp_path: Path) -> dict:
    return {
        "betfair": {"username": "u", "password": "p", "app_key": "k"},
        "paths": {"results_csv_dir": str(tmp_path)},
        "user": {},
        "schedule": {},
    }


def _use_creds(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "betfair_results_downloader.__main__._load_creds_and_schedule",
        lambda validate=False: (_creds(tmp_path), ScheduleConfig()),
    )


def test_racecard_captures_with_the_bet_markets_and_logs_out(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    client = MagicMock()
    result = RacecardResult(
        captured=5, stored=7, truncated_slices=0, message="Racecard: ok"
    )
    with (
        patch(
            "betfair_results_downloader.scheduler.auth.build_api_client",
            return_value=client,
        ),
        patch(
            "betfair_results_downloader.racecard.update_racecard", return_value=result
        ) as update,
    ):
        assert main(["racecard"]) == 0

    assert "OK: Racecard: ok" in capsys.readouterr().out
    assert update.call_args.kwargs["cache_dir"] == tmp_path / ".cache"
    assert update.call_args.kwargs["bet_market_keys"] == set()
    client.logout.assert_called_once()


def test_racecard_failure_exits_1_without_slack(tmp_path, capsys, monkeypatch) -> None:
    _use_creds(monkeypatch, tmp_path)
    with (
        patch(
            "betfair_results_downloader.scheduler.auth.build_api_client",
            return_value=MagicMock(),
        ),
        patch(
            "betfair_results_downloader.racecard.update_racecard",
            side_effect=RuntimeError("catalogue down"),
        ),
        patch("betfair_results_downloader.__main__._post_to_slack") as slack,
    ):
        assert main(["racecard"]) == 1

    assert "catalogue down" in capsys.readouterr().out
    slack.assert_not_called()


def test_export_market_results_writes_the_feed(tmp_path, capsys, monkeypatch) -> None:
    _use_creds(monkeypatch, tmp_path)
    (tmp_path / "cleared_orders_cleaned.csv").write_text(
        "betId,marketId,eventTypeId,settledDate,profit,evt_eventName,mkt_marketName\n"
        "1,1.100,1,2026-11-14T07:00:00.000Z,5.0,A v B,Correct Score\n"
    )
    assert main(["export-market-results"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK: Results feed: 0 markets")  # commission unknown: held
    assert (tmp_path / FEED_FILENAME).exists()
    assert (tmp_path / META_FILENAME).exists()


def test_export_market_results_tags_irish_meetings_and_audits_the_list(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    (tmp_path / "cleared_orders_cleaned.csv").write_text(
        "betId,marketId,eventTypeId,settledDate,profit,evt_eventName,mkt_marketName\n"
        "1,1.100,7,2026-11-13T13:35:00.000Z,-2.0,00:30 Thurles,Win\n"
        "2,1.101,7,2026-11-13T14:05:00.000Z,-2.0,01:00 Kempton,Win\n"
    )
    cache = tmp_path / ".cache"
    cache.mkdir()
    (cache / "market_commission.csv").write_text(
        "marketId,eventTypeId,settledDateUtc,betCount,grossProfit,commission,"
        "fetchedUtc\n"
        "1.100,7,2026-11-13T13:35:00.000Z,1,-2.00,0.00,2026-11-13T15:00:00Z\n"
        "1.101,7,2026-11-13T14:05:00.000Z,1,-2.00,0.00,2026-11-13T15:00:00Z\n"
    )
    (cache / "market_settlement_status.csv").write_text(
        "marketId,status,activeRunners,source,checkedUtc,firstPendingUtc,"
        "closedObservedUtc,lastPendingUtc\n"
        "1.100,CLOSED,0,book,2026-11-13T15:00:00Z,,2026-11-13T15:00:00Z,\n"
        "1.101,CLOSED,0,book,2026-11-13T15:00:00Z,,2026-11-13T15:00:00Z,\n"
    )
    (cache / "venue_tracks.csv").write_text(
        "eventTypeId,venue,track,source,firstSeenUtc\n"
        "7,Thurles,Thurles,racecard,2026-11-01T00:00:00Z\n"
        "7,Kempton,Kempton,racecard,2026-11-01T00:00:00Z\n"
    )
    # The racecard holds neither race, only an Irish course the list lacks.
    (cache / "racecard.csv").write_text(
        "marketId,eventTypeId,eventId,eventName,venue,countryCode,marketName,"
        "marketStartTime,capturedUtc\n"
        "1.900,7,9,Newcourse 13th Nov,Newcourse,IE,2m Hrd,"
        "2026-11-13T13:00:00Z,2026-11-13T12:00:00Z\n"
    )

    assert main(["export-market-results"]) == 0

    out = capsys.readouterr().out
    assert "OK: Results feed: 2 markets" in out
    assert "counts as UK (Newcourse)" in out
    feed = (tmp_path / FEED_FILENAME).read_text()
    assert "Horse Racing / Thurles (IRE) 14th Nov : Win" in feed
    assert "Horse Racing / Kempton 14th Nov : Win" in feed


def test_export_market_results_fails_without_a_canonical(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    assert main(["export-market-results"]) == 1
    assert "results feed not rebuilt" in capsys.readouterr().out


def test_racecard_plist_runs_hourly_at_half_past(tmp_path: Path) -> None:
    plist = launchd.build_racecard_plist(tmp_path, Path("/py"), tmp_path / "logs")
    assert plist["Label"] == launchd.RACECARD_LABEL
    assert plist["ProgramArguments"] == [
        "/py",
        "-m",
        "betfair_results_downloader",
        "racecard",
    ]
    assert plist["StartCalendarInterval"] == [{"Minute": 30}]
    assert plist["KeepAlive"] is False and plist["RunAtLoad"] is False


def test_install_racecard_replaces_a_loaded_copy(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    class _Ok:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(
        launchd.subprocess, "run", lambda cmd, **_k: calls.append(cmd) or _Ok()
    )
    target = tmp_path / "agents" / "racecard.plist"
    with (
        patch.object(launchd, "AGENTS_DIR", tmp_path / "agents"),
        patch.object(launchd, "RACECARD_PLIST_PATH", target),
    ):
        result = launchd.LaunchdInstaller().install_racecard(
            repo_root=tmp_path, venv_python_path=Path("/py"), log_dir=tmp_path
        )

    assert result["ok"]
    assert plistlib.loads(target.read_bytes())["Label"] == launchd.RACECARD_LABEL
    assert calls[0][:2] == ["launchctl", "bootout"]
    assert calls[1][:2] == ["launchctl", "bootstrap"]


def test_uninstall_racecard_removes_the_plist(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        launchd.subprocess,
        "run",
        lambda args, **_kw: subprocess.CompletedProcess(args, 0, "", ""),
    )
    target = tmp_path / "racecard.plist"
    target.write_bytes(b"x")
    with patch.object(launchd, "RACECARD_PLIST_PATH", target):
        assert launchd.LaunchdInstaller().uninstall_racecard()["ok"]
    assert not target.exists()


class _FakeInstaller:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def install_racecard(self, **kwargs):
        self.calls.append("install_racecard")
        return {"ok": True, "message": "installed racecard"}

    def uninstall_racecard(self):
        self.calls.append("uninstall_racecard")
        return {"ok": True, "message": "uninstalled racecard"}

    def status(self):
        return {"installed": False, "message": "scheduler not installed"}

    def racecard_status(self):
        return {"installed": True, "loaded": True}

    def install_retry(self, **kwargs):
        self.calls.append("install_retry")
        return {"ok": True, "message": "installed retry"}

    def uninstall_retry(self):
        self.calls.append("uninstall_retry")
        return {"ok": True, "message": "uninstalled retry"}

    def retry_status(self):
        return {"installed": False, "loaded": False}

    def openssl_guard_status(self):
        return [
            "scheduler job: /opt/homebrew/opt/openssl@3/lib",
            "retry job: not set (run 'schedule install-retry')",
        ]


def test_schedule_dispatches_the_racecard_actions(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    fake = _FakeInstaller()
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer", lambda: fake
    )
    assert main(["schedule", "install-racecard"]) == 0
    assert main(["schedule", "uninstall-racecard"]) == 0
    assert fake.calls == ["install_racecard", "uninstall_racecard"]
    out = capsys.readouterr().out
    assert "installed racecard" in out and "uninstalled racecard" in out


def test_schedule_status_reports_the_racecard_job(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer",
        _FakeInstaller,
    )
    assert main(["schedule", "status"]) == 0
    assert "racecard job  : installed=True loaded=True" in capsys.readouterr().out


def test_schedule_status_reports_the_openssl_setting_of_the_azure_jobs(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer",
        _FakeInstaller,
    )
    assert main(["schedule", "status"]) == 0
    out = capsys.readouterr().out
    assert "  odbc openssl  : scheduler job: /opt/homebrew/opt/openssl@3/lib" in out
    assert "  odbc openssl  : retry job: not set (run 'schedule install-retry')" in out


def test_schedule_dispatches_the_retry_actions_and_reports_the_job(
    tmp_path, capsys, monkeypatch
) -> None:
    _use_creds(monkeypatch, tmp_path)
    fake = _FakeInstaller()
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer", lambda: fake
    )
    assert main(["schedule", "install-retry"]) == 0
    assert main(["schedule", "uninstall-retry"]) == 0
    assert fake.calls == ["install_retry", "uninstall_retry"]
    capsys.readouterr()
    assert main(["schedule", "status"]) == 0
    assert (
        "retry job     : installed=False loaded=False (run 'schedule install-retry')"
        in capsys.readouterr().out
    )


class _FullInstaller(_FakeInstaller):
    def uninstall(self):
        self.calls.append("uninstall")
        return {"ok": True, "message": "uninstalled scheduler"}


@pytest.mark.parametrize(
    "action", ["uninstall", "uninstall-retry", "uninstall-racecard"]
)
def test_uninstall_needs_no_credentials(action: str, monkeypatch) -> None:
    """A broken configuration must never stop a job being switched off."""

    def no_credentials(*_args, **_kwargs):
        raise AssertionError("uninstall must not read credentials.json")

    monkeypatch.setattr(
        "betfair_results_downloader.__main__._load_creds_and_schedule",
        no_credentials,
    )
    fake = _FullInstaller()
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer", lambda: fake
    )
    assert main(["schedule", action]) == 0
    assert fake.calls == [action.replace("-", "_")]


def test_uninstall_names_the_jobs_it_leaves_installed(capsys, monkeypatch) -> None:
    fake = _FullInstaller()
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer", lambda: fake
    )
    assert main(["schedule", "uninstall"]) == 0
    out = capsys.readouterr().out
    # The fake reports the racecard job installed and the retry job absent.
    assert "the racecard job is still installed" in out
    assert "schedule uninstall-racecard" in out
    assert "retry job is still installed" not in out


def test_uninstall_fails_when_launchd_keeps_the_job(tmp_path, monkeypatch) -> None:
    """
    bootout can fail while the job stays loaded; saying "uninstalled" then
    would be false, because the job keeps firing until logout.
    """

    def fake_run(args, **_kw):
        if args[:2] == ["launchctl", "bootout"]:
            return subprocess.CompletedProcess(args, 5, "", "Input/output error")
        listing = f"-\t0\t{launchd.RETRY_LABEL}\n"
        return subprocess.CompletedProcess(args, 0, listing, "")

    monkeypatch.setattr(launchd.subprocess, "run", fake_run)
    waits: list[float] = []
    monkeypatch.setattr(launchd.time, "sleep", waits.append)
    target = tmp_path / "retry.plist"
    target.write_bytes(b"x")
    with patch.object(launchd, "RETRY_PLIST_PATH", target):
        result = launchd.LaunchdInstaller().uninstall_retry()
    assert result["ok"] is False
    assert "still has" in result["message"]
    assert "Input/output error" in result["message"]
    assert "launchctl bootout" in result["message"]
    assert not target.exists(), "the plist goes so the job cannot return at login"
    assert sum(waits) == launchd.UNLOAD_WAIT_SECONDS, "it waits before giving up"

    # Running it again must not call the still-loaded job "nothing to
    # uninstall" just because the first attempt removed the plist.
    with patch.object(launchd, "RETRY_PLIST_PATH", target):
        again = launchd.LaunchdInstaller().uninstall_retry()
    assert again["ok"] is False


def test_uninstall_tolerates_a_bootout_failure_when_the_job_was_not_loaded(
    tmp_path, monkeypatch
) -> None:
    def fake_run(args, **_kw):
        if args[:2] == ["launchctl", "bootout"]:
            return subprocess.CompletedProcess(args, 3, "", "No such process")
        return subprocess.CompletedProcess(args, 0, "-\t0\tcom.example.other\n", "")

    monkeypatch.setattr(launchd.subprocess, "run", fake_run)
    target = tmp_path / "scheduler.plist"
    target.write_bytes(b"x")
    with patch.object(launchd, "PLIST_PATH", target):
        result = launchd.LaunchdInstaller().uninstall()
    assert result["ok"] is True
    assert not target.exists()


def test_a_label_that_only_starts_the_same_is_not_this_job(monkeypatch) -> None:
    listing = f"-\t0\t{launchd.LABEL}.retry\n"
    monkeypatch.setattr(
        launchd.subprocess,
        "run",
        lambda args, **_kw: subprocess.CompletedProcess(args, 0, listing, ""),
    )
    assert launchd._is_loaded(launchd.LABEL) is False
    assert launchd._is_loaded(f"{launchd.LABEL}.retry") is True


def test_uninstall_waits_for_a_job_caught_mid_run(tmp_path, monkeypatch) -> None:
    """launchd lists a running job for a moment after a successful bootout."""
    listings = [f"123\t0\t{launchd.LABEL}\n", f"123\t0\t{launchd.LABEL}\n", ""]

    def fake_run(args, **_kw):
        if args[:2] == ["launchctl", "list"]:
            return subprocess.CompletedProcess(args, 0, listings.pop(0), "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(launchd.subprocess, "run", fake_run)
    waits: list[float] = []
    monkeypatch.setattr(launchd.time, "sleep", waits.append)
    target = tmp_path / "scheduler.plist"
    target.write_bytes(b"x")
    with patch.object(launchd, "PLIST_PATH", target):
        result = launchd.LaunchdInstaller().uninstall()
    assert result["ok"] is True
    assert len(waits) == 2


def test_uninstall_does_not_claim_success_when_the_listing_fails(
    tmp_path, monkeypatch
) -> None:
    def fake_run(args, **_kw):
        code = 1 if args[:2] == ["launchctl", "list"] else 0
        return subprocess.CompletedProcess(args, code, "", "")

    monkeypatch.setattr(launchd.subprocess, "run", fake_run)
    target = tmp_path / "scheduler.plist"
    target.write_bytes(b"x")
    with patch.object(launchd, "PLIST_PATH", target):
        result = launchd.LaunchdInstaller().uninstall()
    assert result["ok"] is False
    assert "could not be confirmed" in result["message"]
