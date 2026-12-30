"""
scheduler/installers/launchd.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
macOS launchd-based scheduler installer (Phase 3.1).

Generates a LaunchAgent plist with ``StartCalendarInterval`` entries derived
from ``schedule.primary_time`` + ``schedule.retry_times``, then loads/unloads
it via ``launchctl bootstrap``/``bootout``.

Plist label: ``com.betfair.results.scheduler``
Plist path:  ``~/Library/LaunchAgents/com.betfair.results.scheduler.plist``
"""

from __future__ import annotations

import os
import platform
import plistlib
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from ...config import ScheduleConfig, parse_hh_mm

LABEL = "com.betfair.results.scheduler"
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
PLIST_PATH = AGENTS_DIR / f"{LABEL}.plist"

# The hourly racecard capture (see racecard). Its own job, not extra times on
# the scheduler: a capture is one login and a few catalogue calls, while a
# scheduled run downloads, rewrites the canonical and publishes to Azure.
RACECARD_LABEL = "com.betfair.results.racecard"
RACECARD_PLIST_PATH = AGENTS_DIR / f"{RACECARD_LABEL}.plist"

# Half past every hour, clear of the scheduled runs on the hour. A
# StartCalendarInterval with only a Minute key fires every hour; racing runs
# around the clock in Sydney time (UK and US meetings run overnight), so
# there are no quiet hours to skip.
RACECARD_MINUTE = 30

# The hourly retry (see scheduler.retry): its own job so the scheduler's four
# times stay what `schedule status` reports, and so it can be removed without
# touching them. On the hour, clear of the racecard capture at half past.
RETRY_LABEL = "com.betfair.results.retry"
RETRY_PLIST_PATH = AGENTS_DIR / f"{RETRY_LABEL}.plist"
RETRY_MINUTE = 0

# Where Homebrew keeps OpenSSL 3, by the architecture it was built for:
# Apple silicon under /opt/homebrew, Intel under /usr/local. The versioned
# path (``openssl@3``) holds OpenSSL 3 for as long as it is installed,
# whichever version Homebrew currently calls plain ``openssl``.
#
# Only the directory for the installing Python's architecture is offered.
# A Mac can carry both Homebrews (an Intel one left over, used through
# Rosetta), and a process cannot load the other architecture's libraries:
# pointing an Intel Python at the Apple silicon copy would be announced as
# a guard and guard nothing.
OPENSSL3_LIB_DIR_BY_MACHINE: dict[str, Path] = {
    "arm64": Path("/opt/homebrew/opt/openssl@3/lib"),
    "x86_64": Path("/usr/local/opt/openssl@3/lib"),
}


# What a directory must hold to stand in for the one the driver asks for.
# dyld matches ``DYLD_LIBRARY_PATH`` by file name, and the driver asks for
# the unversioned pair; the versioned pair is what makes it OpenSSL 3.
_OPENSSL3_LIBRARIES = (
    "libssl.dylib",
    "libcrypto.dylib",
    "libssl.3.dylib",
    "libcrypto.3.dylib",
)


def _holds_openssl3(lib_dir: Path) -> bool:
    """Whether ``lib_dir`` has every OpenSSL 3 library the driver needs."""
    return all((lib_dir / name).is_file() for name in _OPENSSL3_LIBRARIES)


def find_openssl3_lib_dir() -> Path | None:
    """
    Homebrew's OpenSSL 3 directory for this Python's architecture, or
    ``None`` when there is none or it does not hold OpenSSL 3.

    "This Python" is the one running the install, which is the one the CLI
    writes into the job.
    """
    lib_dir = OPENSSL3_LIB_DIR_BY_MACHINE.get(platform.machine())
    if lib_dir is not None and _holds_openssl3(lib_dir):
        return lib_dir
    return None


def _azure_job_environment() -> dict[str, dict[str, str]]:
    """
    The ``EnvironmentVariables`` entry for a job that connects to Azure,
    as a dict to merge into its plist; empty when OpenSSL 3 was not found.

    Microsoft's ODBC Driver 18 loads ``libssl.dylib`` from Homebrew's
    unversioned ``opt/openssl`` directory and supports OpenSSL 1.0, 1.1 and
    3.0 only. On 28 Nov 2026 a ``brew upgrade`` made ``openssl`` mean
    OpenSSL 4, and every Azure connection failed until it was pointed back
    by hand. ``DYLD_LIBRARY_PATH`` is searched before the path the driver
    asks for (confirmed with ``DYLD_PRINT_SEARCHING`` in a launchd job), so
    naming the OpenSSL 3 directory here takes the job out of reach of that
    alias. The setting applies to everything the job's process loads, not
    to the driver alone. A Homebrew Python links this same directory. Any
    other Python that ships its own ``libssl.3.dylib`` gets this copy in
    its place, which OpenSSL keeps binary-compatible within version 3.
    """
    lib_dir = find_openssl3_lib_dir()
    if lib_dir is None:
        return {}
    return {"EnvironmentVariables": {"DYLD_LIBRARY_PATH": str(lib_dir)}}


def _openssl_note(plist: dict[str, Any]) -> str:
    """
    What an install message says about the OpenSSL the job will use, read
    from the plist that was written so the two cannot disagree.
    """
    lib_dir = plist.get("EnvironmentVariables", {}).get("DYLD_LIBRARY_PATH")
    if lib_dir is not None:
        return f" The ODBC driver is pointed at OpenSSL 3 in {lib_dir}."
    machine = platform.machine()
    expected = OPENSSL3_LIB_DIR_BY_MACHINE.get(machine)
    looked = (
        f"looked in {expected} for this {machine} Python"
        if expected is not None
        else f"no Homebrew location is known for a {machine} Python"
    )
    return (
        f" OpenSSL 3 was not found under Homebrew ({looked}), so "
        f"the job leaves the ODBC driver to find OpenSSL itself: Azure "
        f"publishing can stop working when Homebrew changes its default "
        f"OpenSSL."
    )


def _openssl_guard_line(job: str, plist_path: Path, install_action: str) -> str | None:
    """
    What ``schedule status`` says about the OpenSSL setting in an installed
    job, or ``None`` when the job is not installed.

    A job installed before the setting existed stays unguarded until it is
    reinstalled, and nothing else shows that until Homebrew next changes
    its default OpenSSL. A setting whose directory has since lost OpenSSL 3
    (``brew uninstall``, a half-finished upgrade) guards nothing either.
    """
    if not plist_path.exists():
        return None
    try:
        # Inside the try as well: a hand-edited plist can parse and still
        # not be the dictionaries and string these lookups expect.
        data = plistlib.loads(plist_path.read_bytes())
        setting = (data.get("EnvironmentVariables") or {}).get("DYLD_LIBRARY_PATH")
        lib_dir = Path(setting) if setting else None
    except Exception as exc:
        return f"{job} job: plist could not be read ({type(exc).__name__})"
    if lib_dir is None:
        return f"{job} job: not set (run 'schedule {install_action}')"
    machine = platform.machine()
    if lib_dir != OPENSSL3_LIB_DIR_BY_MACHINE.get(machine):
        # What an install made before the architecture was considered can
        # hold on a Mac with both Homebrews: libraries this Python cannot
        # load, so a setting that guards nothing. Checked before the
        # contents, because reinstalling OpenSSL there would not help.
        return (
            f"{job} job: {lib_dir}, which is not Homebrew's OpenSSL 3 for "
            f"this {machine} Python (run 'schedule {install_action}')"
        )
    if not _holds_openssl3(lib_dir):
        return (
            f"{job} job: {lib_dir}, which no longer holds OpenSSL 3 "
            f"(run 'brew reinstall openssl@3')"
        )
    return f"{job} job: {lib_dir}"


def _build_calendar_intervals(schedule_cfg: ScheduleConfig) -> list[dict[str, int]]:
    """
    Build a list of ``StartCalendarInterval`` dicts from the schedule config.

    Each entry triggers once per day at the specified hour:minute.
    """
    all_times = [schedule_cfg.primary_time, *list(schedule_cfg.retry_times)]
    intervals = []
    seen: set[str] = set()
    for t in all_times:
        if not t:
            continue
        key = t.strip()
        if key in seen:
            continue
        seen.add(key)
        h, m = parse_hh_mm(key)
        intervals.append({"Hour": h, "Minute": m})
    return intervals


def build_plist(
    schedule_cfg: ScheduleConfig,
    repo_root: Path,
    venv_python_path: Path,
    log_dir: Path,
) -> dict[str, Any]:
    """
    Build the plist dict for the LaunchAgent.

    Parameters
    ----------
    schedule_cfg:
        Parsed schedule configuration.
    repo_root:
        Absolute path to the repository root (WorkingDirectory).
    venv_python_path:
        Absolute path to the Python interpreter to use.
    log_dir:
        Directory for stdout/stderr logs.

    Returns
    -------
    dict
        plist-compatible dict ready for ``plistlib.dumps``.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    intervals = _build_calendar_intervals(schedule_cfg)

    return {
        "Label": LABEL,
        "ProgramArguments": [
            str(venv_python_path),
            "-m",
            "betfair_results_downloader",
            "run",
        ],
        "WorkingDirectory": str(repo_root),
        "StartCalendarInterval": intervals,
        "StandardOutPath": str(log_dir / "launchd.out.log"),
        "StandardErrorPath": str(log_dir / "launchd.err.log"),
        "RunAtLoad": False,
        "KeepAlive": False,
        **_azure_job_environment(),
    }


def build_racecard_plist(
    repo_root: Path,
    venv_python_path: Path,
    log_dir: Path,
) -> dict[str, Any]:
    """
    The plist dict for the hourly racecard job.

    It carries no OpenSSL setting: a capture talks to Betfair only and
    never opens an Azure connection.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    return {
        "Label": RACECARD_LABEL,
        "ProgramArguments": [
            str(venv_python_path),
            "-m",
            "betfair_results_downloader",
            "racecard",
        ],
        "WorkingDirectory": str(repo_root),
        "StartCalendarInterval": [{"Minute": RACECARD_MINUTE}],
        "StandardOutPath": str(log_dir / "racecard.out.log"),
        "StandardErrorPath": str(log_dir / "racecard.err.log"),
        "RunAtLoad": False,
        "KeepAlive": False,
    }


def _scheduled_hours(schedule_cfg: ScheduleConfig) -> set[int]:
    """
    The hours that have a scheduled run, which the retry job leaves alone.

    Read from the installed scheduler plist when there is one, because
    `schedule install --time/--retries` can install times the credentials
    file does not hold, and it is the installed job the retry must not
    collide with. The configured times are added, so a retry never fires
    in an hour either source claims.
    """
    hours = {entry["Hour"] for entry in _build_calendar_intervals(schedule_cfg)}
    hours.update(int(time.split(":")[0]) for time in _installed_times())
    return hours


def build_retry_plist(
    schedule_cfg: ScheduleConfig,
    repo_root: Path,
    venv_python_path: Path,
    log_dir: Path,
) -> dict[str, Any]:
    """
    The plist dict for the hourly retry job: on the hour, every hour that
    has no scheduled run. In an hour that has one, that run is the attempt,
    and a retry beside it would only queue behind the pipeline lock.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    busy = _scheduled_hours(schedule_cfg)
    return {
        "Label": RETRY_LABEL,
        "ProgramArguments": [
            str(venv_python_path),
            "-m",
            "betfair_results_downloader",
            "retry",
        ],
        "WorkingDirectory": str(repo_root),
        "StartCalendarInterval": [
            {"Hour": hour, "Minute": RETRY_MINUTE}
            for hour in range(24)
            if hour not in busy
        ],
        "StandardOutPath": str(log_dir / "retry.out.log"),
        "StandardErrorPath": str(log_dir / "retry.err.log"),
        "RunAtLoad": False,
        "KeepAlive": False,
        **_azure_job_environment(),
    }


def _get_gui_uid() -> str:
    """Return the current user's UID as a string for launchctl domain."""
    return str(os.getuid())


def _installed_times() -> list[str]:
    """
    The times actually baked into the installed plist.

    `schedule install --time` applies an override for that install only and
    writes nothing back to credentials.json, so the configured and installed
    schedules can diverge silently. Reporting both is what makes that
    visible.
    """
    if not PLIST_PATH.exists():
        return []
    try:
        data = plistlib.loads(PLIST_PATH.read_bytes())
    except Exception:
        return []
    intervals = data.get("StartCalendarInterval") or []
    if isinstance(intervals, dict):
        intervals = [intervals]
    return sorted(
        f"{int(i.get('Hour', 0)):02d}:{int(i.get('Minute', 0)):02d}"
        for i in intervals
        if isinstance(i, dict)
    )


def _is_loaded(label: str) -> bool | None:
    """
    Whether launchd has a job with exactly this label loaded.

    None when ``launchctl list`` itself failed: an empty listing from a
    failed command must not be read as "the job is gone".
    """
    result = subprocess.run(
        ["launchctl", "list"], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        return None
    return any(line.split()[-1:] == [label] for line in result.stdout.splitlines())


# How long an uninstall waits for launchd to finish tearing a job down. A
# job caught mid-run is still listed for a moment after a successful
# bootout; calling that a failure would be false and would stop
# `schedule uninstall && schedule install` halfway.
UNLOAD_WAIT_SECONDS = 10.0
UNLOAD_POLL_SECONDS = 1.0


def _still_loaded_after_waiting(label: str) -> bool | None:
    """The job's state once launchd has had time to let go of it."""
    waited = 0.0
    while True:
        loaded = _is_loaded(label)
        if not loaded or waited >= UNLOAD_WAIT_SECONDS:
            return loaded
        time.sleep(UNLOAD_POLL_SECONDS)
        waited += UNLOAD_POLL_SECONDS


def _remove_job(label: str, plist_path: Path, dry_run: bool) -> dict[str, Any]:
    """
    Unload one job and remove its plist, then confirm launchd let go of it.

    A failed ``bootout`` is normal when the job was not loaded, so its exit
    code proves nothing either way. What matters is whether the job is still
    loaded afterwards: if it is, it will keep firing until logout, and
    reporting "uninstalled" would be false. The plist is removed regardless,
    so the job cannot come back at the next login.

    A job can be loaded with no plist (the file was deleted by hand, or an
    earlier uninstall removed it and then failed), so a missing plist alone
    does not mean there is nothing to do.
    """
    if dry_run:
        # A dry run asks launchd nothing and changes nothing.
        if not plist_path.exists():
            return {
                "ok": True,
                "message": f"Plist not found at {plist_path} — nothing to uninstall.",
            }
        return {
            "ok": True,
            "message": f"Dry run: would unload {label} and remove {plist_path}.",
        }

    if not plist_path.exists() and _is_loaded(label) is False:
        return {
            "ok": True,
            "message": f"Plist not found at {plist_path} — nothing to uninstall.",
        }

    target = f"gui/{_get_gui_uid()}/{label}"
    bootout = subprocess.run(
        ["launchctl", "bootout", target],
        capture_output=True,
        text=True,
        check=False,
    )
    plist_path.unlink(missing_ok=True)

    loaded = _still_loaded_after_waiting(label)
    if loaded is None:
        return {
            "ok": False,
            "message": (
                f"FAIL: removed {plist_path}, but 'launchctl list' failed, so "
                f"it could not be confirmed that {label} is unloaded. Check "
                f"with: launchctl print {target}"
            ),
        }
    if loaded:
        detail = (bootout.stderr or "").strip() or f"exit {bootout.returncode}"
        return {
            "ok": False,
            "message": (
                f"FAIL: removed {plist_path}, but launchd still has {label} "
                f"loaded ({detail}). It will keep running until you log out; "
                f"to stop it now run: launchctl bootout {target}"
            ),
        }
    return {
        "ok": True,
        "message": f"Uninstalled {label}. Plist removed from {plist_path}.",
    }


# launchd can refuse a bootstrap that follows a bootout too closely, while
# it is still tearing the old job down ("Bootstrap failed: 5: Input/output
# error"). One retry after this pause covers it.
BOOTSTRAP_RETRY_SECONDS = 2.0


def _replace_loaded_job(label: str, plist_path: Path) -> str | None:
    """
    Load ``plist_path`` in place of any copy of ``label`` already loaded.

    Boots the loaded copy out first. Without that a reinstall with new
    times wrote the plist and then failed on "service already loaded":
    launchd kept the old times while ``schedule status``, which reads the
    file, reported the new ones. A bootout that fails because nothing was
    loaded is the normal first install. Booting out stops a run that is in
    progress, exactly as ``uninstall`` does.

    Returns ``None`` on success, else the message to show. The message
    says when the old job is gone and nothing replaced it: that job will
    never run, so it will never raise a failure alert of its own.
    """
    uid = _get_gui_uid()
    bootout = subprocess.run(
        ["launchctl", "bootout", f"gui/{uid}/{label}"],
        capture_output=True,
        text=True,
        check=False,
    )
    was_loaded = bootout.returncode == 0
    command = ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0 and was_loaded:
        time.sleep(BOOTSTRAP_RETRY_SECONDS)
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode == 0:
        return None
    message = (
        f"Plist written to {plist_path} but launchctl bootstrap failed "
        f"(exit {result.returncode}): {result.stderr.strip()}"
    )
    if was_loaded:
        message += (
            f". The previous {label} job was unloaded first, so NO scheduled "
            f"job is loaded now and nothing will run until this install "
            f"succeeds: fix the cause and run it again."
        )
    return message


class LaunchdInstaller:
    """
    macOS launchd scheduler installer.

    All methods that call ``launchctl`` are designed to fail gracefully with
    clear error messages rather than raising exceptions.
    """

    def install(
        self,
        schedule_cfg: ScheduleConfig,
        repo_root: Path,
        venv_python_path: Path | None = None,
        log_dir: Path | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """
        Generate the plist and register it with launchd.

        Parameters
        ----------
        schedule_cfg:
            Schedule configuration (source of times).
        repo_root:
            Repository root directory.
        venv_python_path:
            Python interpreter path. Defaults to ``sys.executable``.
        log_dir:
            Log directory for launchd stdout/stderr. Defaults to
            ``repo_root/outputs``.
        dry_run:
            If True, generate the plist but do not call launchctl.

        Returns
        -------
        dict
            ``{"ok": bool, "plist_path": str, "message": str}``
        """
        py_path = Path(venv_python_path or sys.executable)
        log = log_dir or (repo_root / "outputs")
        if dry_run:
            # Report without touching anything. Previously the plist was
            # written before this check, so the one run that was supposed to
            # change nothing changed the installed schedule. Building the
            # plist creates the log directory, so a dry run checks the times
            # and asks about OpenSSL without building one.
            _build_calendar_intervals(schedule_cfg)
            return {
                "ok": True,
                "plist_path": str(PLIST_PATH),
                "message": (
                    f"Dry run: would write {PLIST_PATH} and load it via "
                    f"launchctl.{_openssl_note(_azure_job_environment())}"
                ),
            }

        plist_dict = build_plist(schedule_cfg, repo_root, py_path, log)
        plist_bytes = plistlib.dumps(plist_dict, fmt=plistlib.FMT_XML)

        AGENTS_DIR.mkdir(parents=True, exist_ok=True)
        PLIST_PATH.write_bytes(plist_bytes)

        failure = _replace_loaded_job(LABEL, PLIST_PATH)
        if failure:
            return {"ok": False, "plist_path": str(PLIST_PATH), "message": failure}

        return {
            "ok": True,
            "plist_path": str(PLIST_PATH),
            "message": (
                f"Installed and loaded: {LABEL}. "
                f"Plist at {PLIST_PATH}. "
                f"Times: {schedule_cfg.primary_time} + {list(schedule_cfg.retry_times)}."
                f"{_openssl_note(plist_dict)}"
            ),
        }

    def uninstall(self, dry_run: bool = False) -> dict[str, Any]:
        """
        Unload the scheduler job and remove its plist.

        Returns ``{"ok": bool, "message": str}``; ``ok`` is false when launchd
        still has the job loaded afterwards.
        """
        return _remove_job(LABEL, PLIST_PATH, dry_run)

    def install_racecard(
        self,
        repo_root: Path,
        venv_python_path: Path | None = None,
        log_dir: Path | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """
        Write the racecard plist and (re)load it.

        Any loaded copy is booted out first, so re-running the install after
        a repo move or a Python change replaces the job instead of failing
        on "service already loaded".
        """
        py_path = Path(venv_python_path or sys.executable)
        log = log_dir or (repo_root / "outputs")
        if dry_run:
            return {
                "ok": True,
                "plist_path": str(RACECARD_PLIST_PATH),
                "message": (
                    f"Dry run: would write {RACECARD_PLIST_PATH} and load it via launchctl."
                ),
            }
        plist_bytes = plistlib.dumps(
            build_racecard_plist(repo_root, py_path, log), fmt=plistlib.FMT_XML
        )
        AGENTS_DIR.mkdir(parents=True, exist_ok=True)
        RACECARD_PLIST_PATH.write_bytes(plist_bytes)
        failure = _replace_loaded_job(RACECARD_LABEL, RACECARD_PLIST_PATH)
        if failure:
            return {
                "ok": False,
                "plist_path": str(RACECARD_PLIST_PATH),
                "message": failure,
            }
        return {
            "ok": True,
            "plist_path": str(RACECARD_PLIST_PATH),
            "message": (
                f"Installed and loaded: {RACECARD_LABEL} (hourly at "
                f":{RACECARD_MINUTE:02d}). Plist at {RACECARD_PLIST_PATH}."
            ),
        }

    def uninstall_racecard(self, dry_run: bool = False) -> dict[str, Any]:
        """Unload the racecard job and remove its plist."""
        return _remove_job(RACECARD_LABEL, RACECARD_PLIST_PATH, dry_run)

    def install_retry(
        self,
        schedule_cfg: ScheduleConfig,
        repo_root: Path,
        venv_python_path: Path | None = None,
        log_dir: Path | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """
        Write the retry plist and (re)load it. Reinstall after changing the
        scheduled times: the retry hours are the ones those times leave free.
        """
        py_path = Path(venv_python_path or sys.executable)
        log = log_dir or (repo_root / "outputs")
        if dry_run:
            # As in install(): the times are checked, nothing is built.
            _build_calendar_intervals(schedule_cfg)
            return {
                "ok": True,
                "plist_path": str(RETRY_PLIST_PATH),
                "message": (
                    f"Dry run: would write {RETRY_PLIST_PATH} and load it via "
                    f"launchctl.{_openssl_note(_azure_job_environment())}"
                ),
            }
        plist = build_retry_plist(schedule_cfg, repo_root, py_path, log)
        AGENTS_DIR.mkdir(parents=True, exist_ok=True)
        RETRY_PLIST_PATH.write_bytes(plistlib.dumps(plist, fmt=plistlib.FMT_XML))
        failure = _replace_loaded_job(RETRY_LABEL, RETRY_PLIST_PATH)
        if failure:
            return {
                "ok": False,
                "plist_path": str(RETRY_PLIST_PATH),
                "message": failure,
            }
        hours = [entry["Hour"] for entry in plist["StartCalendarInterval"]]
        return {
            "ok": True,
            "plist_path": str(RETRY_PLIST_PATH),
            "message": (
                f"Installed and loaded: {RETRY_LABEL} (on the hour, {len(hours)} "
                f"hours a day; not at the scheduled hours "
                f"{sorted(_scheduled_hours(schedule_cfg))}). "
                f"Plist at {RETRY_PLIST_PATH}.{_openssl_note(plist)}"
            ),
        }

    def uninstall_retry(self, dry_run: bool = False) -> dict[str, Any]:
        """Unload the retry job and remove its plist."""
        return _remove_job(RETRY_LABEL, RETRY_PLIST_PATH, dry_run)

    def retry_status(self) -> dict[str, Any]:
        """Whether the retry job is installed and loaded."""
        installed = RETRY_PLIST_PATH.exists()
        return {
            "installed": installed,
            "loaded": installed and bool(_is_loaded(RETRY_LABEL)),
        }

    def openssl_guard_status(self) -> list[str]:
        """
        One line per installed job that connects to Azure, saying which
        OpenSSL 3 directory it is pointed at or that it is not guarded.
        """
        lines = (
            _openssl_guard_line("scheduler", PLIST_PATH, "install"),
            _openssl_guard_line("retry", RETRY_PLIST_PATH, "install-retry"),
        )
        return [line for line in lines if line is not None]

    def racecard_status(self) -> dict[str, Any]:
        """Whether the racecard job is installed and loaded."""
        installed = RACECARD_PLIST_PATH.exists()
        return {
            "installed": installed,
            "loaded": installed and bool(_is_loaded(RACECARD_LABEL)),
        }

    def status(self) -> dict[str, Any]:
        """
        Return the current status of the LaunchAgent.

        Returns
        -------
        dict
            Keys: ``installed``, ``loaded``, ``pid``, ``last_exit``, ``message``.
        """
        installed = PLIST_PATH.exists()
        installed_times = _installed_times()
        if not installed:
            return {
                "installed": False,
                "loaded": False,
                "pid": None,
                "last_exit": None,
                "installed_times": [],
                "message": f"Not installed (plist not found at {PLIST_PATH}).",
            }

        result = subprocess.run(
            ["launchctl", "list"],
            capture_output=True,
            text=True,
            check=False,
        )
        lines = result.stdout.splitlines()
        for line in lines:
            if LABEL in line:
                # Format: PID   LastExit   Label
                parts = line.split()
                pid = parts[0] if parts[0] != "-" else None
                # launchctl prints "-" for a job that has not run yet, which
                # is exactly the state an unloaded-then-reloaded agent is in.
                # int("-") raised and took `schedule status` down with it.
                last_exit = None
                if len(parts) > 1:
                    try:
                        last_exit = int(parts[1])
                    except ValueError:
                        last_exit = None
                return {
                    "installed": True,
                    "loaded": True,
                    "pid": pid,
                    "last_exit": last_exit,
                    "installed_times": installed_times,
                    "message": f"{LABEL} is loaded (PID={pid}, last_exit={last_exit}).",
                }

        return {
            "installed": True,
            "loaded": False,
            "pid": None,
            "last_exit": None,
            "installed_times": installed_times,
            "message": f"Plist installed at {PLIST_PATH} but not currently loaded by launchd.",
        }

    def logs(self, log_dir: Path, tail_n: int = 50) -> str:
        """
        Return recent log output from run_history.jsonl and launchd log files.

        Parameters
        ----------
        log_dir:
            Directory containing ``run_history.jsonl`` and launchd logs.
        tail_n:
            Number of lines to show from each file.

        Returns
        -------
        str
            Formatted log output.
        """
        import json

        output_parts: list[str] = []

        # run_history.jsonl
        jsonl_path = log_dir / "run_history.jsonl"
        if jsonl_path.exists():
            try:
                lines = jsonl_path.read_text(encoding="utf-8").splitlines()
                recent = lines[-tail_n:]
                output_parts.append(
                    f"=== run_history.jsonl (last {len(recent)} entries) ==="
                )
                for line in recent:
                    try:
                        data = json.loads(line)
                        output_parts.append(
                            f"  {data.get('ts', '?')[:19]}  status={data.get('status', '?')}  "
                            f"rows={data.get('rows_downloaded', '?')}  "
                            f"{data.get('message', '')[:80]}"
                        )
                    except json.JSONDecodeError:
                        output_parts.append(f"  {line[:120]}")
            except Exception as exc:
                output_parts.append(f"run_history.jsonl: could not read ({exc})")
        else:
            output_parts.append("run_history.jsonl: not found.")

        # launchd stderr log
        err_log = log_dir / "launchd.err.log"
        if err_log.exists():
            try:
                lines = err_log.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                recent = lines[-tail_n:]
                output_parts.append(
                    f"\n=== launchd.err.log (last {len(recent)} lines) ==="
                )
                output_parts.extend(f"  {ln}" for ln in recent)
            except Exception as exc:
                output_parts.append(f"launchd.err.log: could not read ({exc})")

        return "\n".join(output_parts) if output_parts else "No logs found."
