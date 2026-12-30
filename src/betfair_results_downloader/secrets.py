from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def repo_root() -> Path:
    # src/betfair_results_downloader/secrets.py -> repo root
    return Path(__file__).resolve().parents[2]


def secrets_dir() -> Path:
    return repo_root() / "secrets"


def credentials_pointer_path() -> Path:
    """
    Stores the user-selected credentials path (if any), so we can load/save credentials.json
    from a custom location while keeping a stable repo default.
    """
    return secrets_dir() / "credentials.location.json"


def _normalize_path(p: str) -> Path:
    path = Path(p).expanduser()
    # If user gives a relative path, treat it as relative to repo root
    if not path.is_absolute():
        path = (repo_root() / path).resolve()
    return path.resolve()


def get_credentials_path() -> Path:
    """
    Resolve the credentials path from the pointer file if it exists and is valid.
    Otherwise, return the repo default secrets/credentials.json.
    """
    default = secrets_dir() / "credentials.json"
    ptr = credentials_pointer_path()

    if not ptr.exists():
        return default

    try:
        # utf-8-sig safely handles UTF-8 BOM if present (Windows editors sometimes add this)
        data = json.loads(ptr.read_text(encoding="utf-8-sig"))
        raw = str(data.get("path", "")).strip()
        if not raw:
            return default
        return _normalize_path(raw)
    except Exception:
        return default


def credentials_path() -> Path:
    """
    Backwards-compatible accessor used throughout the codebase.
    """
    return get_credentials_path()


def _read_json(path: Path) -> dict[str, Any]:
    """
    Read JSON with BOM tolerance.

    Windows tools (including some editors) may save JSON with a UTF-8 BOM.
    json.loads() will error if we read that with plain "utf-8".
    "utf-8-sig" strips BOM if present and behaves like UTF-8 otherwise.
    """
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def get_nested(dct: dict[str, Any], dotted_key: str, default: Any = None) -> Any:
    cur: Any = dct
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


@dataclass
class CredentialValidation:
    ok: bool
    errors: list[str]
    warnings: list[str] = field(default_factory=list)


_HH_MM_RE = re.compile(r"^\d{2}:\d{2}$")


def _validate_schedule_section(
    creds: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """
    Validate the ``schedule`` block of credentials when ``schedule.enabled`` is true.

    Returns ``(errors, warnings)`` — errors are blocking; warnings are informational.
    Returns two empty lists when ``schedule.enabled`` is false (no-op).
    """
    from .config import parse_schedule_config

    schedule_cfg = parse_schedule_config(creds)
    if not schedule_cfg.enabled:
        return [], []

    errors: list[str] = []
    warnings: list[str] = []

    # --- betfair.certs_dir ---
    certs_dir_raw = (get_nested(creds, "betfair.certs_dir") or "").strip()
    if not certs_dir_raw:
        errors.append("schedule.enabled=true requires betfair.certs_dir to be set")
    else:
        certs_path = Path(certs_dir_raw).expanduser()
        if not certs_path.is_dir():
            errors.append(
                f"betfair.certs_dir does not exist or is not a directory: {certs_path}"
            )
        else:
            from .scheduler.auth import CERT_FILENAME, KEY_FILENAME

            missing = [
                name
                for name, p in [
                    (CERT_FILENAME, certs_path / CERT_FILENAME),
                    (KEY_FILENAME, certs_path / KEY_FILENAME),
                ]
                if not p.exists()
            ]
            if missing:
                errors.append(
                    f"betfair.certs_dir is missing cert file(s): {', '.join(missing)}"
                )

    # --- timezone ---
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(schedule_cfg.timezone)
    except Exception:
        errors.append(
            f"schedule.timezone is not a valid IANA timezone: {schedule_cfg.timezone!r}"
        )

    # --- time formats ---
    if not _HH_MM_RE.match(schedule_cfg.primary_time):
        errors.append(
            f"schedule.primary_time must be HH:MM, got: {schedule_cfg.primary_time!r}"
        )
    errors.extend(
        f"schedule.retry_times entry must be HH:MM, got: {t!r}"
        for t in schedule_cfg.retry_times
        if not _HH_MM_RE.match(str(t))
    )

    # --- numeric bounds ---
    if schedule_cfg.max_backfill_days > 365:
        errors.append(
            f"schedule.max_backfill_days must be <= 365, got: {schedule_cfg.max_backfill_days}"
        )
    if schedule_cfg.chunk_days > 90:
        errors.append(
            f"schedule.chunk_days must be <= 90, got: {schedule_cfg.chunk_days}"
        )
    if schedule_cfg.min_overlap_hours < 0:
        errors.append(
            f"schedule.min_overlap_hours must be >= 0, got: {schedule_cfg.min_overlap_hours}"
        )

    # --- Azure publish warnings (not errors) ---
    if schedule_cfg.allow_azure_publish:
        enable_azure = bool(get_nested(creds, "user.enable_azure_sql", False))
        dry_run = bool(get_nested(creds, "user.dry_run", True))
        if not enable_azure:
            warnings.append(
                "schedule.allow_azure_publish=true but user.enable_azure_sql=false "
                "— Azure publish will be skipped"
            )
        if dry_run:
            warnings.append(
                "schedule.allow_azure_publish=true but user.dry_run=true "
                "— Azure publish will be skipped"
            )

    return errors, warnings


def validate_credentials(creds: dict[str, Any]) -> CredentialValidation:
    """
    Validate a credentials dict, collecting all errors before returning.

    Includes schedule-section validation when ``schedule.enabled`` is true;
    skips it entirely (zero behaviour change) when ``schedule.enabled`` is false.
    """
    errors: list[str] = []
    warnings: list[str] = []

    # Betfair required
    if not get_nested(creds, "betfair.username"):
        errors.append("Missing betfair.username")
    if not get_nested(creds, "betfair.password"):
        errors.append("Missing betfair.password")
    if not get_nested(creds, "betfair.app_key"):
        errors.append("Missing betfair.app_key")

    # Azure: only required if enable_azure_sql is true
    enable_azure = bool(get_nested(creds, "user.enable_azure_sql", False))
    if enable_azure:
        if not get_nested(creds, "azure_sql.server"):
            errors.append("Missing azure_sql.server (Azure enabled)")
        if not get_nested(creds, "azure_sql.database"):
            errors.append("Missing azure_sql.database (Azure enabled)")
        if not get_nested(creds, "azure_sql.username"):
            errors.append("Missing azure_sql.username (Azure enabled)")
        if not get_nested(creds, "azure_sql.password"):
            errors.append("Missing azure_sql.password (Azure enabled)")
        # driver is optional; we'll provide a default

    # Results directory: required since H4 removed the OneDrive-guessing
    # fallback. Rejecting it here gives download commands their documented
    # exit 2 for bad configuration instead of a mid-run failure.
    paths_cfg = creds.get("paths")
    if paths_cfg is None:
        paths_cfg = {}
    if not isinstance(paths_cfg, dict):
        errors.append("paths must be an object when present")
    else:
        rdir = paths_cfg.get("results_csv_dir")
        if rdir is not None and not isinstance(rdir, str):
            errors.append(
                f"paths.results_csv_dir must be a string, got {type(rdir).__name__}"
            )
        elif not (rdir or "").strip():
            errors.append(
                "Missing paths.results_csv_dir (required; the "
                "OneDrive-guessing fallback was removed)"
            )
        bdir = paths_cfg.get("backup_dir")
        if bdir is not None and not isinstance(bdir, str):
            errors.append(
                f"paths.backup_dir must be a string when present, "
                f"got {type(bdir).__name__}"
            )
        for key in ("backup_dirs", "backup_extra_files"):
            listed = paths_cfg.get(key)
            if listed is not None and not (
                isinstance(listed, list)
                and all(isinstance(item, str) for item in listed)
            ):
                errors.append(f"paths.{key} must be a list of strings when present")
        tiers = paths_cfg.get("backup_retention")
        if tiers is not None:
            if not isinstance(tiers, dict):
                errors.append("paths.backup_retention must be an object when present")
            else:
                for key, value in tiers.items():
                    if key not in ("daily", "weekly", "monthly"):
                        errors.append(
                            f"paths.backup_retention.{key} is not a tier "
                            f"(use daily, weekly, monthly)"
                        )
                    elif (
                        isinstance(value, bool)
                        or not isinstance(value, int)
                        or value < 0
                    ):
                        errors.append(
                            f"paths.backup_retention.{key} must be a whole "
                            f"number of copies, zero or more"
                        )

    # Schedule validation (no-op when schedule.enabled=false)
    sched_errors, sched_warnings = _validate_schedule_section(creds)
    errors.extend(sched_errors)
    warnings.extend(sched_warnings)

    return CredentialValidation(ok=(len(errors) == 0), errors=errors, warnings=warnings)


def load_credentials(path: Path | None = None) -> dict[str, Any]:
    p = path or credentials_path()
    return _read_json(p)
