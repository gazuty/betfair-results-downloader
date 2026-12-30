"""Tests for Phase 3.1: macOS launchd installer."""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from betfair_results_downloader.config import ScheduleConfig, parse_hh_mm
from betfair_results_downloader.scheduler.installers.launchd import (
    LABEL,
    LaunchdInstaller,
    _build_calendar_intervals,
    build_plist,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _cfg(**overrides) -> ScheduleConfig:
    defaults = {
        "enabled": True,
        "timezone": "Australia/Sydney",
        "primary_time": "06:00",
        "retry_times": ("09:00", "19:00", "23:00"),
        "publish_to_azure": True,
        "allow_azure_publish": False,
        "max_backfill_days": 90,
        "chunk_days": 30,
        "log_dir": "",
    }
    defaults.update(overrides)
    return ScheduleConfig(**defaults)


# ---------------------------------------------------------------------------
# parse_hh_mm
# ---------------------------------------------------------------------------


class TestParseHhMm:
    def test_valid_time(self) -> None:
        assert parse_hh_mm("06:00") == (6, 0)
        assert parse_hh_mm("23:59") == (23, 59)
        assert parse_hh_mm("00:00") == (0, 0)

    def test_invalid_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_hh_mm("not-a-time")  # no colon → ValueError from split logic

        with pytest.raises(ValueError):
            parse_hh_mm("06:00:00")  # extra segment → ValueError on too many parts

    @pytest.mark.parametrize("text", ["24:00", "12:60", "99:99", "7:00", "7am", ""])
    def test_only_a_two_digit_time_of_day_is_accepted(self, text: str) -> None:
        # 25:00 used to be written into the launchd job, which then never
        # fired at the time the user thought they had set.
        with pytest.raises(ValueError):
            parse_hh_mm(text)


# ---------------------------------------------------------------------------
# _build_calendar_intervals
# ---------------------------------------------------------------------------


class TestBuildCalendarIntervals:
    def test_primary_plus_retries(self) -> None:
        cfg = _cfg(primary_time="06:00", retry_times=("09:00", "19:00", "23:00"))
        intervals = _build_calendar_intervals(cfg)
        assert len(intervals) == 4
        assert {"Hour": 6, "Minute": 0} in intervals
        assert {"Hour": 9, "Minute": 0} in intervals
        assert {"Hour": 19, "Minute": 0} in intervals
        assert {"Hour": 23, "Minute": 0} in intervals

    def test_no_retry_times(self) -> None:
        cfg = _cfg(primary_time="07:30", retry_times=())
        intervals = _build_calendar_intervals(cfg)
        assert intervals == [{"Hour": 7, "Minute": 30}]

    def test_deduplicates_times(self) -> None:
        cfg = _cfg(primary_time="06:00", retry_times=("06:00", "09:00"))
        intervals = _build_calendar_intervals(cfg)
        hours = [i["Hour"] for i in intervals]
        assert hours.count(6) == 1  # deduplicated

    def test_empty_retry_strings_skipped(self) -> None:
        cfg = _cfg(primary_time="06:00", retry_times=("", "09:00"))
        intervals = _build_calendar_intervals(cfg)
        assert len(intervals) == 2


# ---------------------------------------------------------------------------
# build_plist
# ---------------------------------------------------------------------------


class TestBuildPlist:
    def test_plist_keys_present(self, tmp_path: Path) -> None:
        cfg = _cfg()
        repo = tmp_path / "repo"
        py = tmp_path / "python"
        log = tmp_path / "logs"
        plist = build_plist(cfg, repo, py, log)

        assert plist["Label"] == LABEL
        assert "ProgramArguments" in plist
        assert "betfair_results_downloader" in " ".join(
            str(a) for a in plist["ProgramArguments"]
        )
        assert "run" in plist["ProgramArguments"]
        assert str(repo) == plist["WorkingDirectory"]
        assert "StartCalendarInterval" in plist
        assert "StandardOutPath" in plist
        assert "StandardErrorPath" in plist

    def test_produces_valid_xml_plist(self, tmp_path: Path) -> None:
        cfg = _cfg()
        repo = tmp_path / "repo"
        py = tmp_path / "python3"
        log = tmp_path / "logs"
        plist_dict = build_plist(cfg, repo, py, log)

        # Must be serialisable to valid XML
        xml_bytes = plistlib.dumps(plist_dict, fmt=plistlib.FMT_XML)
        assert b"<plist" in xml_bytes

        # Round-trip: parse back and verify key fields
        recovered = plistlib.loads(xml_bytes)
        assert recovered["Label"] == LABEL
        assert isinstance(recovered["StartCalendarInterval"], list)
        assert len(recovered["StartCalendarInterval"]) == 4  # primary + 3 retries

    def test_calendar_interval_count_matches_times(self, tmp_path: Path) -> None:
        cfg = _cfg(primary_time="07:00", retry_times=("10:00",))
        plist = build_plist(cfg, tmp_path, tmp_path / "py", tmp_path / "logs")
        assert len(plist["StartCalendarInterval"]) == 2

    def test_log_dir_created(self, tmp_path: Path) -> None:
        log = tmp_path / "a" / "b" / "logs"
        build_plist(_cfg(), tmp_path, tmp_path / "py", log)
        assert log.exists()


# ---------------------------------------------------------------------------
# LaunchdInstaller — install / uninstall (dry-run, no launchctl)
# ---------------------------------------------------------------------------


class TestLaunchdInstallerDryRun:
    def test_install_dry_run_writes_nothing(self, tmp_path: Path) -> None:
        """A dry run must not change the installed schedule."""
        cfg = _cfg()
        installer = LaunchdInstaller()

        # Redirect the plist to a temp location so we don't write to ~/Library
        plist_target = tmp_path / "com.betfair.results.scheduler.plist"
        agents_target = tmp_path

        with (
            patch(
                "betfair_results_downloader.scheduler.installers.launchd.PLIST_PATH",
                plist_target,
            ),
            patch(
                "betfair_results_downloader.scheduler.installers.launchd.AGENTS_DIR",
                agents_target,
            ),
        ):
            result = installer.install(
                schedule_cfg=cfg,
                repo_root=tmp_path,
                venv_python_path=Path(sys.executable),
                log_dir=tmp_path / "logs",
                dry_run=True,
            )

        assert result["ok"] is True
        assert not plist_target.exists(), (
            "dry run must not write the plist -- it previously wrote it before "
            "checking the flag, so the one run meant to change nothing did"
        )
        assert "Dry run" in result["message"]

    def test_uninstall_dry_run_removes_nothing(self, tmp_path: Path) -> None:
        plist_target = tmp_path / "com.betfair.results.scheduler.plist"
        plist_target.write_bytes(b"placeholder")

        installer = LaunchdInstaller()
        with patch(
            "betfair_results_downloader.scheduler.installers.launchd.PLIST_PATH",
            plist_target,
        ):
            result = installer.uninstall(dry_run=True)

        assert result["ok"] is True
        assert plist_target.exists(), "dry run must not remove the plist"
        assert "Dry run" in result["message"]

    def test_uninstall_when_not_installed(self) -> None:
        installer = LaunchdInstaller()
        with patch(
            "betfair_results_downloader.scheduler.installers.launchd.PLIST_PATH",
            Path("/nonexistent/nowhere.plist"),
        ):
            result = installer.uninstall(dry_run=True)
        assert result["ok"] is True
        assert "nothing to uninstall" in result["message"].lower()

    def test_plist_content_has_correct_times(self, tmp_path: Path) -> None:
        """
        Build the plist directly rather than through install(dry_run=True):
        a dry run no longer writes anything, and using it as a way to produce
        a file to inspect was relying on the bug it is named after.
        """
        cfg = _cfg(primary_time="07:30", retry_times=("11:00",))

        data = build_plist(cfg, tmp_path, Path(sys.executable), tmp_path / "logs")

        intervals = data["StartCalendarInterval"]
        assert {"Hour": 7, "Minute": 30} in intervals
        assert {"Hour": 11, "Minute": 0} in intervals
        assert len(intervals) == 2, "exactly the configured times, no more"
        assert data["Label"] == LABEL


class TestInstalledTimesReporting:
    def test_installed_times_read_from_the_plist(self, tmp_path: Path) -> None:
        """
        `schedule install --time` overrides the plist for that install only
        and writes nothing back to credentials.json, so the configured and
        installed schedules can diverge with nothing to reveal it. status()
        now reports what is actually installed.
        """
        from betfair_results_downloader.scheduler.installers import launchd

        plist_target = tmp_path / f"{LABEL}.plist"
        data = build_plist(
            _cfg(primary_time="07:30", retry_times=("11:00", "23:15")),
            tmp_path,
            Path(sys.executable),
            tmp_path / "logs",
        )
        plist_target.write_bytes(plistlib.dumps(data))

        with patch.object(launchd, "PLIST_PATH", plist_target):
            assert launchd._installed_times() == ["07:30", "11:00", "23:15"]

    def test_installed_times_empty_when_absent(self, tmp_path: Path) -> None:
        from betfair_results_downloader.scheduler.installers import launchd

        with patch.object(launchd, "PLIST_PATH", tmp_path / "nope.plist"):
            assert launchd._installed_times() == []

    def test_installed_times_survives_a_corrupt_plist(self, tmp_path: Path) -> None:
        from betfair_results_downloader.scheduler.installers import launchd

        bad = tmp_path / f"{LABEL}.plist"
        bad.write_bytes(b"not a plist")
        with patch.object(launchd, "PLIST_PATH", bad):
            assert launchd._installed_times() == []


def test_status_does_not_crash_on_a_dash_pid(monkeypatch, tmp_path: Path) -> None:
    """
    launchctl prints "-" for a job that has not run yet -- the state an
    unloaded-then-reloaded agent is in. int("-") took `schedule status` down.
    """
    from betfair_results_downloader.scheduler.installers import launchd

    plist_target = tmp_path / f"{LABEL}.plist"
    plist_target.write_bytes(plistlib.dumps({"Label": LABEL}))

    class _Result:
        stdout = f"-\t-\t{LABEL}\n"

    monkeypatch.setattr(launchd.subprocess, "run", lambda *a, **k: _Result())

    with patch.object(launchd, "PLIST_PATH", plist_target):
        info = launchd.LaunchdInstaller().status()

    assert info["loaded"] is True
    assert info["pid"] is None
    assert info["last_exit"] is None


# ---------------------------------------------------------------------------
# install: a loaded job is replaced, not collided with
# ---------------------------------------------------------------------------


def _install_with(
    monkeypatch,
    tmp_path: Path,
    bootstrap_code: int = 0,
    bootout_code: int = 3,
    bootstrap_codes: tuple[int, ...] = (),
    **cfg,
):
    """
    Run install() with launchctl recorded; returns (result, calls, plist).

    ``bootout_code`` 3 is "nothing loaded" (a first install), 0 a loaded
    copy removed. ``bootstrap_codes`` gives one exit code per attempt.
    """
    import subprocess

    from betfair_results_downloader.scheduler.installers import launchd

    plist = tmp_path / "com.betfair.results.scheduler.plist"
    monkeypatch.setattr(launchd, "PLIST_PATH", plist)
    monkeypatch.setattr(launchd, "AGENTS_DIR", tmp_path)
    calls: list[list[str]] = []

    def fake_run(args, **_kwargs):
        calls.append(list(args))
        if args[1] == "bootout":
            return subprocess.CompletedProcess(
                args, bootout_code, "", "No such process"
            )
        code = attempts.pop(0) if attempts else bootstrap_code
        return subprocess.CompletedProcess(args, code, "", "boom")

    attempts = list(bootstrap_codes)
    monkeypatch.setattr(launchd.subprocess, "run", fake_run)
    monkeypatch.setattr(launchd.time, "sleep", lambda seconds: calls.append(["sleep"]))
    result = LaunchdInstaller().install(
        schedule_cfg=_cfg(**cfg),
        repo_root=tmp_path,
        venv_python_path=Path(sys.executable),
        log_dir=tmp_path / "logs",
    )
    return result, calls, plist


def test_install_boots_out_a_loaded_copy_before_bootstrapping(
    monkeypatch, tmp_path: Path
) -> None:
    """
    Without the bootout a reinstall failed on "service already loaded" after
    rewriting the plist: launchd kept the old times, the file showed the new.
    """
    result, calls, plist = _install_with(monkeypatch, tmp_path, primary_time="07:15")
    assert result["ok"] is True
    assert [c[1] for c in calls] == ["bootout", "bootstrap"]
    assert calls[0][2].endswith(f"/{LABEL}")
    assert calls[1][3] == str(plist)
    written = plistlib.loads(plist.read_bytes())["StartCalendarInterval"]
    assert {"Hour": 7, "Minute": 15} in written


def test_a_first_install_succeeds_though_there_is_nothing_to_boot_out(
    monkeypatch, tmp_path: Path
) -> None:
    result, calls, _plist = _install_with(monkeypatch, tmp_path)
    assert result["ok"] is True and "Installed and loaded" in result["message"]
    assert len(calls) == 2


def test_a_failed_bootstrap_is_still_reported(monkeypatch, tmp_path: Path) -> None:
    result, _calls, _plist = _install_with(monkeypatch, tmp_path, bootstrap_code=5)
    assert result["ok"] is False
    assert "launchctl bootstrap failed (exit 5): boom" in result["message"]


def test_a_bootstrap_refused_right_after_the_bootout_is_tried_once_more(
    monkeypatch, tmp_path: Path
) -> None:
    """launchd can refuse while it is still tearing the old job down."""
    result, calls, _plist = _install_with(
        monkeypatch, tmp_path, bootout_code=0, bootstrap_codes=(5, 0)
    )
    assert result["ok"] is True
    assert [c[0] if c == ["sleep"] else c[1] for c in calls] == [
        "bootout",
        "bootstrap",
        "sleep",
        "bootstrap",
    ]


def test_a_job_booted_out_and_not_replaced_is_called_out(
    monkeypatch, tmp_path: Path
) -> None:
    """
    The worst outcome of a reinstall: the old job is gone and the new one
    did not load. That job will never run, so it can never alert; the
    install's own message is the only warning there will be.
    """
    result, calls, _plist = _install_with(
        monkeypatch, tmp_path, bootout_code=0, bootstrap_codes=(5, 5)
    )
    assert result["ok"] is False
    assert "launchctl bootstrap failed (exit 5): boom" in result["message"]
    assert "NO scheduled job is loaded now" in result["message"]
    assert sum(1 for c in calls if c[:2] == ["launchctl", "bootstrap"]) == 2


def test_a_failed_first_install_does_not_claim_a_job_was_unloaded(
    monkeypatch, tmp_path: Path
) -> None:
    result, calls, _plist = _install_with(monkeypatch, tmp_path, bootstrap_code=5)
    assert result["ok"] is False
    assert "NO scheduled job" not in result["message"]
    assert ["sleep"] not in calls, "nothing was torn down, so nothing to wait for"


def test_install_racecard_calls_out_a_job_it_unloaded_and_could_not_replace(
    monkeypatch, tmp_path: Path
) -> None:
    import subprocess

    from betfair_results_downloader.scheduler.installers import launchd

    monkeypatch.setattr(launchd, "RACECARD_PLIST_PATH", tmp_path / "racecard.plist")
    monkeypatch.setattr(launchd, "AGENTS_DIR", tmp_path)
    monkeypatch.setattr(launchd.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        launchd.subprocess,
        "run",
        lambda args, **_kw: subprocess.CompletedProcess(
            args, 0 if args[1] == "bootout" else 5, "", "boom"
        ),
    )
    result = LaunchdInstaller().install_racecard(
        repo_root=tmp_path, venv_python_path=Path(sys.executable), log_dir=tmp_path
    )
    assert result["ok"] is False
    assert f"previous {launchd.RACECARD_LABEL} job was unloaded" in result["message"]


# ---------------------------------------------------------------------------
# OpenSSL 3 for the ODBC driver
# ---------------------------------------------------------------------------

OPENSSL3_FILES = (
    "libssl.dylib",
    "libcrypto.dylib",
    "libssl.3.dylib",
    "libcrypto.3.dylib",
)


def _openssl3_dir(
    parent: Path, name: str = "openssl@3", files: tuple[str, ...] = OPENSSL3_FILES
) -> Path:
    """A directory shaped like Homebrew's OpenSSL 3 ``lib``."""
    lib = parent / name / "lib"
    lib.mkdir(parents=True)
    for file_name in files:
        (lib / file_name).write_bytes(b"")
    return lib


def _use_openssl_dir(monkeypatch, lib_dir: Path, machine: str = "arm64") -> None:
    """Make ``lib_dir`` Homebrew's OpenSSL 3 for a Python of ``machine``."""
    from betfair_results_downloader.scheduler.installers import launchd

    monkeypatch.setattr(launchd, "OPENSSL3_LIB_DIR_BY_MACHINE", {machine: lib_dir})
    monkeypatch.setattr(launchd.platform, "machine", lambda: machine)


def test_the_directory_for_this_pythons_architecture_is_used(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    lib = _openssl3_dir(tmp_path)
    _use_openssl_dir(monkeypatch, lib)
    assert launchd.find_openssl3_lib_dir() == lib


def test_the_other_architectures_openssl_is_not_offered(
    monkeypatch, tmp_path: Path
) -> None:
    """
    A Mac with both Homebrews: an Intel Python cannot load the Apple
    silicon libraries, so pointing it at them would guard nothing.
    """
    from betfair_results_downloader.scheduler.installers import launchd

    arm = _openssl3_dir(tmp_path, "arm")
    monkeypatch.setattr(launchd, "OPENSSL3_LIB_DIR_BY_MACHINE", {"arm64": arm})
    monkeypatch.setattr(launchd.platform, "machine", lambda: "x86_64")
    assert launchd.find_openssl3_lib_dir() is None

    intel = _openssl3_dir(tmp_path, "intel")
    monkeypatch.setattr(
        launchd, "OPENSSL3_LIB_DIR_BY_MACHINE", {"arm64": arm, "x86_64": intel}
    )
    assert launchd.find_openssl3_lib_dir() == intel


@pytest.mark.parametrize(
    "files",
    [
        None,  # no directory at all
        (),  # a keg of another version, or a removed one
        # The driver asks for the unversioned names: without them the
        # setting would be announced as a guard and guard nothing.
        ("libssl.3.dylib", "libcrypto.3.dylib"),
        # Unversioned names alone could be any OpenSSL.
        ("libssl.dylib", "libcrypto.dylib"),
        # A half-removed keg.
        ("libssl.dylib", "libcrypto.dylib", "libssl.3.dylib"),
    ],
)
def test_a_directory_without_all_of_openssl_3_is_not_used(
    monkeypatch, tmp_path: Path, files: tuple[str, ...] | None
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    lib = (
        tmp_path / "absent" / "lib"
        if files is None
        else _openssl3_dir(tmp_path, files=files)
    )
    _use_openssl_dir(monkeypatch, lib)
    assert launchd.find_openssl3_lib_dir() is None


def test_jobs_that_reach_azure_carry_the_openssl_3_directory(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    lib = _openssl3_dir(tmp_path)
    _use_openssl_dir(monkeypatch, lib)
    monkeypatch.setattr(launchd, "PLIST_PATH", tmp_path / "absent.plist")
    expected = {"DYLD_LIBRARY_PATH": str(lib)}

    for plist in (
        build_plist(_cfg(), tmp_path, tmp_path / "py", tmp_path / "logs"),
        launchd.build_retry_plist(_cfg(), tmp_path, tmp_path / "py", tmp_path / "logs"),
    ):
        # Through the XML launchd reads, not only the dict.
        recovered = plistlib.loads(plistlib.dumps(plist, fmt=plistlib.FMT_XML))
        assert recovered["EnvironmentVariables"] == expected


def test_the_racecard_job_carries_no_openssl_setting(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    _use_openssl_dir(monkeypatch, _openssl3_dir(tmp_path))
    plist = launchd.build_racecard_plist(tmp_path, tmp_path / "py", tmp_path / "logs")
    assert "EnvironmentVariables" not in plist


def test_without_openssl_3_the_jobs_set_no_environment(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    _use_openssl_dir(monkeypatch, tmp_path / "absent" / "lib")
    monkeypatch.setattr(launchd, "PLIST_PATH", tmp_path / "absent.plist")
    # An empty or wrong DYLD_LIBRARY_PATH would be worse than none.
    for plist in (
        build_plist(_cfg(), tmp_path, tmp_path / "py", tmp_path / "logs"),
        launchd.build_retry_plist(_cfg(), tmp_path, tmp_path / "py", tmp_path / "logs"),
    ):
        assert "EnvironmentVariables" not in plist


def test_install_writes_the_setting_and_says_which_openssl_it_chose(
    monkeypatch, tmp_path: Path
) -> None:
    lib = _openssl3_dir(tmp_path)
    _use_openssl_dir(monkeypatch, lib)
    result, _calls, plist = _install_with(monkeypatch, tmp_path)
    assert result["ok"] is True
    assert f"pointed at OpenSSL 3 in {lib}" in result["message"]
    installed = plistlib.loads(plist.read_bytes())
    assert installed["EnvironmentVariables"] == {"DYLD_LIBRARY_PATH": str(lib)}


def test_install_announces_that_openssl_3_was_not_found(
    monkeypatch, tmp_path: Path
) -> None:
    absent = tmp_path / "absent" / "lib"
    _use_openssl_dir(monkeypatch, absent)
    result, _calls, plist = _install_with(monkeypatch, tmp_path)
    # The install still succeeds: Azure publishing is optional, and the
    # driver may find OpenSSL by itself.
    assert result["ok"] is True
    assert "OpenSSL 3 was not found" in result["message"]
    assert f"looked in {absent} for this arm64 Python" in result["message"]
    assert "EnvironmentVariables" not in plistlib.loads(plist.read_bytes())


def test_install_says_when_no_location_is_known_for_the_architecture(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    monkeypatch.setattr(launchd.platform, "machine", lambda: "riscv64")
    result, _calls, _plist = _install_with(monkeypatch, tmp_path)
    assert "no Homebrew location is known for a riscv64 Python" in result["message"]


@pytest.mark.parametrize("found", [True, False])
def test_install_retry_says_which_openssl_it_chose(
    monkeypatch, tmp_path: Path, found: bool
) -> None:
    import subprocess

    from betfair_results_downloader.scheduler.installers import launchd

    lib = _openssl3_dir(tmp_path) if found else tmp_path / "absent" / "lib"
    _use_openssl_dir(monkeypatch, lib)
    target = tmp_path / "retry.plist"
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", target)
    monkeypatch.setattr(launchd, "PLIST_PATH", tmp_path / "absent.plist")
    monkeypatch.setattr(launchd, "AGENTS_DIR", tmp_path)
    monkeypatch.setattr(
        launchd.subprocess,
        "run",
        lambda args, **_kw: subprocess.CompletedProcess(args, 0, "", ""),
    )
    result = LaunchdInstaller().install_retry(
        schedule_cfg=_cfg(),
        repo_root=tmp_path,
        venv_python_path=Path(sys.executable),
        log_dir=tmp_path / "logs",
    )
    assert result["ok"] is True
    installed = plistlib.loads(target.read_bytes())
    if found:
        assert f"pointed at OpenSSL 3 in {lib}" in result["message"]
        assert installed["EnvironmentVariables"] == {"DYLD_LIBRARY_PATH": str(lib)}
    else:
        assert "OpenSSL 3 was not found" in result["message"]
        assert "EnvironmentVariables" not in installed


@pytest.mark.parametrize("found", [True, False])
def test_a_dry_run_says_what_the_install_would_do_about_openssl(
    monkeypatch, tmp_path: Path, found: bool
) -> None:
    """The dry run reports the same OpenSSL choice the install would make."""
    from betfair_results_downloader.scheduler.installers import launchd

    lib = _openssl3_dir(tmp_path) if found else tmp_path / "absent" / "lib"
    _use_openssl_dir(monkeypatch, lib)
    monkeypatch.setattr(launchd, "PLIST_PATH", tmp_path / "scheduler.plist")
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", tmp_path / "retry.plist")
    installer = LaunchdInstaller()
    retry_logs = tmp_path / "retry-logs"
    messages = [
        installer.install(
            schedule_cfg=_cfg(),
            repo_root=tmp_path,
            log_dir=tmp_path / "logs",
            dry_run=True,
        )["message"],
        installer.install_retry(
            schedule_cfg=_cfg(), repo_root=tmp_path, log_dir=retry_logs, dry_run=True
        )["message"],
    ]
    expected = f"pointed at OpenSSL 3 in {lib}" if found else "OpenSSL 3 was not found"
    for message in messages:
        assert message.startswith("Dry run") and expected in message
    assert not (tmp_path / "scheduler.plist").exists()
    assert not (tmp_path / "retry.plist").exists()
    for log_dir in (tmp_path / "logs", retry_logs):
        assert not log_dir.exists(), "a dry run must not create the log directory"


@pytest.mark.parametrize("install", ["install", "install_retry"])
def test_a_dry_run_still_refuses_times_the_install_would_refuse(
    tmp_path: Path, install: str
) -> None:
    with pytest.raises(ValueError):
        getattr(LaunchdInstaller(), install)(
            schedule_cfg=_cfg(primary_time="not-a-time"),
            repo_root=tmp_path,
            log_dir=tmp_path / "logs",
            dry_run=True,
        )


# ---------------------------------------------------------------------------
# schedule status: which installed jobs carry the setting
# ---------------------------------------------------------------------------


def _installed_job(path: Path, environment: dict[str, str] | None) -> None:
    plist: dict = {"Label": "job"}
    if environment is not None:
        plist["EnvironmentVariables"] = environment
    path.write_bytes(plistlib.dumps(plist))


def test_status_reports_the_openssl_setting_of_each_azure_job(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    lib = _openssl3_dir(tmp_path)
    _use_openssl_dir(monkeypatch, lib)
    scheduler, retry = tmp_path / "scheduler.plist", tmp_path / "retry.plist"
    monkeypatch.setattr(launchd, "PLIST_PATH", scheduler)
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", retry)
    _installed_job(scheduler, {"DYLD_LIBRARY_PATH": str(lib)})
    # Installed before the setting existed.
    _installed_job(retry, None)

    assert LaunchdInstaller().openssl_guard_status() == [
        f"scheduler job: {lib}",
        "retry job: not set (run 'schedule install-retry')",
    ]


def test_status_says_when_the_directory_no_longer_holds_openssl_3(
    monkeypatch, tmp_path: Path
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    gone = tmp_path / "removed" / "lib"
    _use_openssl_dir(monkeypatch, gone)
    scheduler = tmp_path / "scheduler.plist"
    monkeypatch.setattr(launchd, "PLIST_PATH", scheduler)
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", tmp_path / "absent.plist")
    _installed_job(scheduler, {"DYLD_LIBRARY_PATH": str(gone)})

    # The retry job is not installed, so it has no line.
    assert LaunchdInstaller().openssl_guard_status() == [
        f"scheduler job: {gone}, which no longer holds OpenSSL 3 "
        f"(run 'brew reinstall openssl@3')"
    ]


def test_status_announces_a_plist_it_cannot_read(monkeypatch, tmp_path: Path) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    scheduler = tmp_path / "scheduler.plist"
    scheduler.write_bytes(b"not a plist")
    monkeypatch.setattr(launchd, "PLIST_PATH", scheduler)
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", tmp_path / "absent.plist")

    (line,) = LaunchdInstaller().openssl_guard_status()
    assert line.startswith("scheduler job: plist could not be read (")


def test_status_says_when_the_directory_is_for_the_other_architecture(
    monkeypatch, tmp_path: Path
) -> None:
    """
    A Mac with both Homebrews and a job installed before the architecture
    was considered: the directory holds OpenSSL 3, but not one this Python
    can load.
    """
    from betfair_results_downloader.scheduler.installers import launchd

    arm, intel = _openssl3_dir(tmp_path, "arm"), _openssl3_dir(tmp_path, "intel")
    monkeypatch.setattr(
        launchd, "OPENSSL3_LIB_DIR_BY_MACHINE", {"arm64": arm, "x86_64": intel}
    )
    monkeypatch.setattr(launchd.platform, "machine", lambda: "x86_64")
    scheduler = tmp_path / "scheduler.plist"
    monkeypatch.setattr(launchd, "PLIST_PATH", scheduler)
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", tmp_path / "absent.plist")
    _installed_job(scheduler, {"DYLD_LIBRARY_PATH": str(arm)})

    wrong_architecture = [
        f"scheduler job: {arm}, which is not Homebrew's OpenSSL 3 for this "
        f"x86_64 Python (run 'schedule install')"
    ]
    assert LaunchdInstaller().openssl_guard_status() == wrong_architecture

    # Still the answer when that directory has lost OpenSSL 3 as well:
    # reinstalling OpenSSL into a Homebrew this Python cannot use fixes
    # nothing, reinstalling the job does.
    (arm / "libssl.3.dylib").unlink()
    assert LaunchdInstaller().openssl_guard_status() == wrong_architecture


@pytest.mark.parametrize(
    "plist",
    [
        ["not", "a", "dictionary"],
        {"EnvironmentVariables": "DYLD_LIBRARY_PATH=/somewhere"},
        {"EnvironmentVariables": {"DYLD_LIBRARY_PATH": 1}},
        {"EnvironmentVariables": {"DYLD_LIBRARY_PATH": ["/somewhere"]}},
    ],
)
def test_status_announces_a_plist_of_the_wrong_shape(
    monkeypatch, tmp_path: Path, plist
) -> None:
    from betfair_results_downloader.scheduler.installers import launchd

    scheduler = tmp_path / "scheduler.plist"
    scheduler.write_bytes(plistlib.dumps(plist))
    monkeypatch.setattr(launchd, "PLIST_PATH", scheduler)
    monkeypatch.setattr(launchd, "RETRY_PLIST_PATH", tmp_path / "absent.plist")

    (line,) = LaunchdInstaller().openssl_guard_status()
    assert line.startswith("scheduler job: plist could not be read (")
