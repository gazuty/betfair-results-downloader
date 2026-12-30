from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Betfair event type IDs. Downloads fetch all settled orders regardless of
# sport; Azure publishing is fixed to these two IDs (see
# downloader_core.DEFAULT_AZURE_EVENT_TYPE_IDS).
EVENTTYPE_HORSES = 7
EVENTTYPE_GREYHOUNDS = 4339


class ConfigError(ValueError):
    """A setting in credentials.json has the wrong type or an impossible value."""


def read_bool(section: dict[str, Any], key: str, default: bool, *, where: str) -> bool:
    """
    ``section[key]`` as a real JSON boolean; ``default`` when absent or null.

    ``bool()`` is not used: it reads the string ``"false"`` as true, and
    these settings include the gates that allow writes to a database. An
    absent or null setting takes the default, which for every gate is the
    closed position.
    """
    value = section.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ConfigError(
            f"{where}.{key} must be true or false, got {value!r} "
            f"({type(value).__name__})"
        )
    return value


def read_int(section: dict[str, Any], key: str, default: int, *, where: str) -> int:
    """``section[key]`` as a whole number; ``default`` when absent or null."""
    value = section.get(key)
    if value is None:
        return default
    # bool is an int in Python; true is not a number of days.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(
            f"{where}.{key} must be a whole number, got {value!r} "
            f"({type(value).__name__})"
        )
    return value


_HH_MM_RE = re.compile(r"^(\d{2}):(\d{2})$")


def parse_hh_mm(text: str) -> tuple[int, int]:
    """
    ``"06:00"`` -> ``(6, 0)``. Raises ValueError unless it is a 24-hour time
    of day written with two digits each side, the one spelling the settings
    file, the command line and the launchd job all share.
    """
    match = _HH_MM_RE.match(str(text).strip())
    if not match:
        raise ValueError(f"expected a time as HH:MM, got {text!r}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ValueError(f"{text!r} is not a time of day (00:00 to 23:59)")
    return hour, minute


@dataclass(frozen=True)
class ScheduleConfig:
    enabled: bool = False
    timezone: str = "Australia/Sydney"
    primary_time: str = "06:00"
    retry_times: tuple[str, ...] = ("09:00", "19:00", "23:00")
    publish_to_azure: bool = True
    allow_azure_publish: bool = False
    max_backfill_days: int = 90
    chunk_days: int = 30
    min_overlap_hours: int = 2
    log_dir: str = ""


def parse_schedule_config(creds: dict[str, Any]) -> ScheduleConfig:
    """
    The ``schedule`` section with its defaults. Raises :class:`ConfigError`
    when a flag is not a boolean or a number is not a whole number; ranges
    are checked by ``secrets.validate_credentials``.
    """
    s = creds.get("schedule") or {}
    if not isinstance(s, dict):
        raise ConfigError("schedule must be an object when present")
    raw_retry = s.get("retry_times", ["09:00", "19:00", "23:00"])
    if raw_retry is not None and not isinstance(raw_retry, (list, tuple)):
        raise ConfigError("schedule.retry_times must be a list of HH:MM times")
    where = "schedule"
    return ScheduleConfig(
        enabled=read_bool(s, "enabled", False, where=where),
        timezone=str(s.get("timezone", "Australia/Sydney")),
        primary_time=str(s.get("primary_time", "06:00")),
        retry_times=tuple(str(t) for t in raw_retry) if raw_retry else (),
        publish_to_azure=read_bool(s, "publish_to_azure", True, where=where),
        allow_azure_publish=read_bool(s, "allow_azure_publish", False, where=where),
        max_backfill_days=read_int(s, "max_backfill_days", 90, where=where),
        chunk_days=read_int(s, "chunk_days", 30, where=where),
        min_overlap_hours=read_int(s, "min_overlap_hours", 2, where=where),
        log_dir=str(s.get("log_dir", "")),
    )


@dataclass(frozen=True)
class UserSettings:
    """The ``user`` section's switches and limits, typed and defaulted."""

    enable_azure_sql: bool = False
    dry_run: bool = True
    snapshot_retention_days: int = 14
    compress_snapshots: bool = True
    canonical_archive_months: int = 12


def parse_user_settings(creds: dict[str, Any]) -> UserSettings:
    """The ``user`` section with its defaults. Raises :class:`ConfigError`."""
    u = creds.get("user") or {}
    if not isinstance(u, dict):
        raise ConfigError("user must be an object when present")
    where = "user"
    return UserSettings(
        enable_azure_sql=read_bool(u, "enable_azure_sql", False, where=where),
        dry_run=read_bool(u, "dry_run", True, where=where),
        snapshot_retention_days=read_int(u, "snapshot_retention_days", 14, where=where),
        compress_snapshots=read_bool(u, "compress_snapshots", True, where=where),
        canonical_archive_months=read_int(
            u, "canonical_archive_months", 12, where=where
        ),
    )


def azure_sql_enabled(creds: dict[str, Any]) -> bool:
    """
    True when ``user.enable_azure_sql`` is on: the one switch without which
    no command opens a database connection, for reading or writing. (The
    two one-off table scripts under ``scripts/`` are run by hand and connect
    on their own.)
    """
    return parse_user_settings(creds).enable_azure_sql
