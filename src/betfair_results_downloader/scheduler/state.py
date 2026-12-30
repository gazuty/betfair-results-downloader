"""
scheduler/state.py
~~~~~~~~~~~~~~~~~~
Schedule state persistence layer for scheduled downloader runs.

Storage mechanisms:

1. **Azure ``dbo.ScheduleState``** — remote source of truth for both day-level
   coverage fields and the latest confirmed settled timestamp checkpoint used by
   intraday incremental scheduling.

2. **``run_history.jsonl``** — append-only local log of every run attempt.

3. **Marker files** — zero-byte files used for lightweight operational audit.
   These are no longer used to suppress later intraday scheduled runs.

All public functions are designed to be called from ``runner.py`` and
``gap_detector.py``; they never crash the caller on transient failures.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from ..azure_common import build_conn_str as _build_conn_str
from ..azure_common import explain_connect_error
from ..config import azure_sql_enabled

logger = logging.getLogger(__name__)


@dataclass
class ScheduleStateRow:
    """One row from ``dbo.ScheduleState`` for the current user."""

    user_id: str
    last_covered_date_utc: date | None
    last_covered_date_local: date | None
    last_covered_timezone: str | None
    last_confirmed_settled_at_utc: datetime | None
    last_successful_download_started_utc: datetime | None
    last_successful_download_finished_utc: datetime | None
    last_run_started_utc: datetime | None
    last_run_finished_utc: datetime | None
    last_run_status: str | None
    last_run_message: str | None
    updated_utc: datetime | None


def _get_db_user_id(creds: dict[str, Any]) -> str:
    user = creds.get("user") or {}
    return str(user.get("db_user_id") or user.get("user_id") or "").strip()


def azure_state_enabled(creds: dict[str, Any]) -> bool:
    """
    True when the run checkpoint lives in Azure: ``user.enable_azure_sql`` is
    on and a server is named.

    A filled-in ``azure_sql`` block alone is not enough. Someone who copied
    the example settings but left Azure switched off has asked for no
    database connection, and gets none: gap detection uses the canonical CSV.
    """
    azsql = creds.get("azure_sql") or {}
    return azure_sql_enabled(creds) and bool(azsql.get("server"))


def _open_azure_connection(creds: dict[str, Any]) -> Any | None:
    azsql = creds.get("azure_sql") or {}
    if not azure_state_enabled(creds):
        logger.debug("Azure SQL is off or has no server, skipping Azure state.")
        return None

    try:
        import pyodbc
    except ImportError:
        logger.warning("pyodbc not installed, Azure ScheduleState unavailable.")
        return None

    try:
        conn_str = _build_conn_str(azsql)
        return pyodbc.connect(conn_str, autocommit=False)
    except Exception as exc:
        logger.warning(
            "Azure connection failed: %s, falling back to CSV state.",
            explain_connect_error(exc),
        )
        return None


def _coerce_optional_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return None


def read_schedule_state(creds: dict[str, Any]) -> ScheduleStateRow | None:
    user_id = _get_db_user_id(creds)
    if not user_id:
        logger.warning(
            "Cannot read ScheduleState: db_user_id / user_id not set in credentials."
        )
        return None

    conn = _open_azure_connection(creds)
    if conn is None:
        return None

    try:
        # pyodbc's `with conn` commits on exit and leaves the connection
        # open; closing() is what releases it.
        with contextlib.closing(conn), conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT UserID, LastCoveredDateUtc, LastCoveredDateLocal, LastCoveredTimezone, "
                "LastConfirmedSettledAtUtc, LastSuccessfulDownloadStartedUtc, LastSuccessfulDownloadFinishedUtc, "
                "LastRunStartedUtc, LastRunFinishedUtc, LastRunStatus, LastRunMessage, UpdatedUtc "
                "FROM dbo.ScheduleState WHERE UserID = ?",
                user_id,
            )
            row = cursor.fetchone()
            if row is None:
                return None
            return ScheduleStateRow(
                user_id=str(row[0]),
                last_covered_date_utc=row[1].date()
                if isinstance(row[1], datetime)
                else row[1],
                last_covered_date_local=row[2].date()
                if isinstance(row[2], datetime)
                else row[2],
                last_covered_timezone=str(row[3]) if row[3] is not None else None,
                last_confirmed_settled_at_utc=_coerce_optional_datetime(row[4]),
                last_successful_download_started_utc=_coerce_optional_datetime(row[5]),
                last_successful_download_finished_utc=_coerce_optional_datetime(row[6]),
                last_run_started_utc=_coerce_optional_datetime(row[7]),
                last_run_finished_utc=_coerce_optional_datetime(row[8]),
                last_run_status=str(row[9]) if row[9] is not None else None,
                last_run_message=str(row[10]) if row[10] is not None else None,
                updated_utc=_coerce_optional_datetime(row[11]),
            )
    except Exception as exc:
        logger.warning("Failed to read ScheduleState from Azure: %s", exc)
        return None


def upsert_schedule_state(
    creds: dict[str, Any],
    last_covered_date_utc: date,
    last_covered_date_local: date,
    last_covered_timezone: str,
    status: str,
    message: str,
    run_started_utc: datetime | None = None,
    run_finished_utc: datetime | None = None,
    last_confirmed_settled_at_utc: datetime | None = None,
    last_successful_download_started_utc: datetime | None = None,
    last_successful_download_finished_utc: datetime | None = None,
) -> bool:
    user_id = _get_db_user_id(creds)
    if not user_id:
        logger.warning("Cannot upsert ScheduleState: db_user_id / user_id not set.")
        return False

    conn = _open_azure_connection(creds)
    if conn is None:
        return False

    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    started = (
        run_started_utc.astimezone(timezone.utc).replace(tzinfo=None)
        if run_started_utc
        else now_utc
    )
    finished = (
        run_finished_utc.astimezone(timezone.utc).replace(tzinfo=None)
        if run_finished_utc
        else now_utc
    )
    confirmed = (
        last_confirmed_settled_at_utc.astimezone(timezone.utc).replace(tzinfo=None)
        if last_confirmed_settled_at_utc
        else None
    )
    download_started = (
        last_successful_download_started_utc.astimezone(timezone.utc).replace(
            tzinfo=None
        )
        if last_successful_download_started_utc
        else None
    )
    download_finished = (
        last_successful_download_finished_utc.astimezone(timezone.utc).replace(
            tzinfo=None
        )
        if last_successful_download_finished_utc
        else None
    )
    truncated_message = (message or "")[:1000]

    # WITH (HOLDLOCK): serialize concurrent MERGEs from two machines so the
    # classic MERGE upsert race cannot raise a duplicate-key error.
    # LastConfirmedSettledAtUtc is monotonic non-decreasing: a NULL parameter
    # keeps the stored checkpoint (e.g. an empty download confirmed nothing),
    # and an older value never rewinds it.
    merge_sql = """\
MERGE dbo.ScheduleState WITH (HOLDLOCK) AS target
USING (SELECT ? AS UserID) AS source ON target.UserID = source.UserID
WHEN MATCHED THEN
    UPDATE SET
        LastCoveredDateUtc                 = ?,
        LastCoveredDateLocal               = ?,
        LastCoveredTimezone                = ?,
        LastConfirmedSettledAtUtc          = CASE
            WHEN ? IS NULL THEN target.LastConfirmedSettledAtUtc
            WHEN target.LastConfirmedSettledAtUtc IS NULL
                 OR ? > target.LastConfirmedSettledAtUtc THEN ?
            ELSE target.LastConfirmedSettledAtUtc
        END,
        LastSuccessfulDownloadStartedUtc   = ?,
        LastSuccessfulDownloadFinishedUtc  = ?,
        LastRunStartedUtc                  = ?,
        LastRunFinishedUtc                 = ?,
        LastRunStatus                      = ?,
        LastRunMessage                     = ?,
        UpdatedUtc                         = SYSUTCDATETIME()
WHEN NOT MATCHED THEN
    INSERT (UserID, LastCoveredDateUtc, LastCoveredDateLocal, LastCoveredTimezone,
            LastConfirmedSettledAtUtc, LastSuccessfulDownloadStartedUtc, LastSuccessfulDownloadFinishedUtc,
            LastRunStartedUtc, LastRunFinishedUtc, LastRunStatus, LastRunMessage)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
"""
    try:
        # pyodbc's `with conn` commits on exit and leaves the connection
        # open; closing() is what releases it.
        with contextlib.closing(conn), conn:
            cursor = conn.cursor()
            cursor.execute(
                merge_sql,
                user_id,
                last_covered_date_utc,
                last_covered_date_local,
                last_covered_timezone,
                confirmed,
                confirmed,
                confirmed,
                download_started,
                download_finished,
                started,
                finished,
                status[:16],
                truncated_message,
                user_id,
                last_covered_date_utc,
                last_covered_date_local,
                last_covered_timezone,
                confirmed,
                download_started,
                download_finished,
                started,
                finished,
                status[:16],
                truncated_message,
            )
            conn.commit()
        return True
    except Exception as exc:
        logger.warning("Failed to upsert ScheduleState: %s", exc)
        return False


def _ends_mid_line(path: Path) -> bool:
    """True when ``path`` has content that does not end with a newline."""
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                return False
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) != b"\n"
    except OSError:
        return False


def append_run_history(
    log_dir: str | Path, run_record: dict[str, Any], *, durable: bool = False
) -> bool:
    """
    Append one record to ``run_history.jsonl``; True when it was written.

    Never raises: the history must not be what fails a run. The result
    matters to the hourly retry, whose only state is this file: an attempt
    that could not be recorded will not be retried, and the caller must not
    tell anyone that it will. ``durable`` flushes the line to disk before
    returning, for the record a retry writes to claim its attempt: opening
    a file for append can succeed on a full disk where writing a line fails.
    """
    if not log_dir:
        logger.debug("append_run_history: log_dir empty, skipping.")
        return False

    try:
        log_path = Path(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)
        record = dict(run_record)
        if "ts" not in record:
            record["ts"] = datetime.now(timezone.utc).isoformat()
        jsonl_path = log_path / "run_history.jsonl"
        line = json.dumps(record, default=str) + "\n"
        if _ends_mid_line(jsonl_path):
            # A crash or a failed write left the last record without its
            # newline. Appended straight on, this record would become part
            # of that fragment and be unreadable along with it.
            line = "\n" + line
        with jsonl_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            if durable:
                fh.flush()
                os.fsync(fh.fileno())
    except Exception as exc:
        logger.warning("Failed to append to run_history.jsonl: %s", exc)
        return False
    return True


def _marker_filename(marker_date: date, marker_namespace: str = "local") -> str:
    return f"last_success_{marker_namespace}_{marker_date.isoformat()}.marker"


def write_today_success_marker(
    log_dir: str | Path, today_date: date, marker_namespace: str = "local"
) -> None:
    if not log_dir:
        logger.debug("write_today_success_marker: log_dir empty, skipping.")
        return
    try:
        log_path = Path(log_dir)
        log_path.mkdir(parents=True, exist_ok=True)
        marker = log_path / _marker_filename(today_date, marker_namespace)
        marker.touch(exist_ok=True)
    except Exception as exc:
        logger.warning("Failed to write success marker: %s", exc)
