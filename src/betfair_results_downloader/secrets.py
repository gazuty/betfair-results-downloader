from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .config import ScheduleConfig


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


class CredentialsPointerError(ValueError):
    """``secrets/credentials.location.json`` exists but cannot be used."""


def _normalize_path(p: str) -> Path:
    path = Path(p).expanduser()
    # If user gives a relative path, treat it as relative to repo root
    if not path.is_absolute():
        path = (repo_root() / path).resolve()
    return path.resolve()


def get_credentials_path() -> Path:
    """
    The credentials path: the one the pointer file names, or the repo
    default ``secrets/credentials.json`` when there is no pointer file or it
    holds an empty path. Raises :class:`CredentialsPointerError` when the
    pointer file exists but cannot be used.
    """
    default = secrets_dir() / "credentials.json"
    ptr = credentials_pointer_path()

    if not ptr.exists():
        return default

    # A pointer that exists but cannot be read must not fall back to the repo
    # default: that would quietly run the tool against a different
    # credentials file from the one the user chose.
    try:
        # utf-8-sig safely handles UTF-8 BOM if present (Windows editors sometimes add this)
        data = json.loads(ptr.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise CredentialsPointerError(
            f"{ptr} cannot be read ({type(exc).__name__}: {exc}). Fix or delete "
            f'it; it should contain {{"path": "/path/to/credentials.json"}}.'
        ) from exc
    if not isinstance(data, dict):
        raise CredentialsPointerError(
            f"{ptr} must contain an object like "
            f'{{"path": "/path/to/credentials.json"}}.'
        )
    raw = data.get("path")
    if not isinstance(raw, str):
        # A mistyped key ({"pth": ...}) is the likeliest slip when editing
        # by hand, and must not select the default file without a word.
        raise CredentialsPointerError(
            f'{ptr} has no "path" text; it should contain '
            f'{{"path": "/path/to/credentials.json"}}.'
        )
    if not raw.strip():
        # An explicit empty path is how "use the default" is written.
        return default
    try:
        return _normalize_path(raw.strip())
    except (RuntimeError, OSError, ValueError) as exc:
        # e.g. "~nosuchuser/credentials.json" cannot be expanded.
        raise CredentialsPointerError(
            f"{ptr} names a path that cannot be used ({type(exc).__name__}: {exc})."
        ) from exc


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


def _validate_schedule_section(
    creds: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """
    Validate the ``schedule`` block. Returns ``(errors, warnings)``.

    Types, the timezone and the numeric limits are checked always: every
    download reads them whether or not ``schedule.enabled`` is set.

    ``primary_time`` and ``retry_times`` are read only when a launchd job is
    installed, so with ``schedule.enabled`` false a bad one is a warning (a
    download does not need it) and ``schedule install`` refuses it. The
    certificate files are checked only when ``schedule.enabled`` is true,
    because only unattended runs need them.
    """
    from .config import ConfigError, parse_schedule_config, parse_user_settings

    try:
        schedule_cfg = parse_schedule_config(creds)
    except ConfigError as exc:
        return [str(exc)], []

    errors: list[str] = []
    warnings: list[str] = []

    if schedule_cfg.enabled:
        errors.extend(_certificate_errors(creds))

    # --- timezone ---
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(schedule_cfg.timezone)
    except Exception:
        errors.append(
            f"schedule.timezone is not a valid IANA timezone: {schedule_cfg.timezone!r}"
        )

    # --- times of day ---
    time_problems = schedule_time_problems(schedule_cfg)
    if schedule_cfg.enabled:
        errors.extend(time_problems)
    else:
        warnings.extend(
            f"{problem} (needed only by `schedule install`)"
            for problem in time_problems
        )

    # --- numeric bounds ---
    # Zero or less is refused as well as too much: a look-back of no days
    # makes every run an empty success, and a chunk of no days never advances.
    if not 1 <= schedule_cfg.max_backfill_days <= 365:
        errors.append(
            f"schedule.max_backfill_days must be between 1 and 365, "
            f"got: {schedule_cfg.max_backfill_days}"
        )
    if not 1 <= schedule_cfg.chunk_days <= 90:
        errors.append(
            f"schedule.chunk_days must be between 1 and 90, "
            f"got: {schedule_cfg.chunk_days}"
        )
    if schedule_cfg.min_overlap_hours < 0:
        errors.append(
            f"schedule.min_overlap_hours must be >= 0, got: {schedule_cfg.min_overlap_hours}"
        )

    # --- Azure publish warnings (not errors) ---
    try:
        user = parse_user_settings(creds)
    except ConfigError:
        # Reported by the user section's own validation.
        return errors, warnings
    if schedule_cfg.allow_azure_publish:
        skipped = "Azure publish will be skipped"
        if not user.enable_azure_sql:
            warnings.append(
                "schedule.allow_azure_publish=true but user.enable_azure_sql=false "
                f"— {skipped}"
            )
        if user.dry_run:
            warnings.append(
                f"schedule.allow_azure_publish=true but user.dry_run=true — {skipped}"
            )

    return errors, warnings


def schedule_time_problems(schedule_cfg: ScheduleConfig) -> list[str]:
    """Each of the schedule's times that is not a 24-hour ``HH:MM``."""
    from .config import parse_hh_mm

    problems = []
    for label, value in [
        ("schedule.primary_time", schedule_cfg.primary_time),
        *(("schedule.retry_times entry", t) for t in schedule_cfg.retry_times),
    ]:
        try:
            parse_hh_mm(value)
        except ValueError:
            problems.append(f"{label} must be a time as HH:MM, got: {value!r}")
    return problems


def _certificate_errors(creds: dict[str, Any]) -> list[str]:
    """Problems with ``betfair.certs_dir``, which unattended logins need."""
    certs_dir_raw = str(get_nested(creds, "betfair.certs_dir") or "").strip()
    if not certs_dir_raw:
        return ["schedule.enabled=true requires betfair.certs_dir to be set"]
    certs_path = Path(certs_dir_raw).expanduser()
    if not certs_path.is_dir():
        return [f"betfair.certs_dir does not exist or is not a directory: {certs_path}"]

    from .scheduler.auth import CERT_FILENAME, KEY_FILENAME

    missing = [
        name
        for name in (CERT_FILENAME, KEY_FILENAME)
        if not (certs_path / name).exists()
    ]
    if missing:
        return [f"betfair.certs_dir is missing cert file(s): {', '.join(missing)}"]
    return []


def _validate_user_section(
    creds: dict[str, Any],
) -> tuple[list[str], list[str]]:
    """
    Validate the ``user`` switches and limits, and what Azure needs when on.

    Returns ``(errors, warnings)``.
    """
    from .config import ConfigError, parse_schedule_config, parse_user_settings

    try:
        user = parse_user_settings(creds)
    except ConfigError as exc:
        return [str(exc)], []

    errors: list[str] = []
    warnings: list[str] = []

    # Zero is a setting, not a mistake: it switches pruning or archival off.
    if user.snapshot_retention_days < 0:
        errors.append(
            f"user.snapshot_retention_days must be zero (keep all) or more, "
            f"got: {user.snapshot_retention_days}"
        )
    if user.canonical_archive_months < 0:
        errors.append(
            f"user.canonical_archive_months must be zero (off) or more, "
            f"got: {user.canonical_archive_months}"
        )

    if user.enable_azure_sql:
        errors.extend(
            f"Missing azure_sql.{key} (Azure enabled)"
            for key in ("server", "database", "username", "password")
            if not get_nested(creds, f"azure_sql.{key}")
        )
        # driver is optional; a default is provided.

    try:
        schedule_cfg = parse_schedule_config(creds)
    except ConfigError:
        # Reported by the schedule section's own validation.
        return errors, warnings

    db_user_id = get_nested(creds, "user.db_user_id")
    if db_user_id is not None and not isinstance(db_user_id, str):
        errors.append(
            f"user.db_user_id must be text in quotes, got {type(db_user_id).__name__}"
        )
        db_user_id = None
    has_db_user_id = bool((db_user_id or "").strip())
    publish_gates_open = (
        user.enable_azure_sql
        and not user.dry_run
        and schedule_cfg.publish_to_azure
        and schedule_cfg.allow_azure_publish
    )
    if publish_gates_open and not has_db_user_id:
        # Every published row is filed under this id. Without it the publish
        # is refused at the last step, after the download; say so up front.
        errors.append(
            "Missing user.db_user_id (required to publish to Azure; "
            "user.user_id is not used for publishing)"
        )

    return errors, warnings


def validate_credentials(creds: dict[str, Any]) -> CredentialValidation:
    """
    Validate a credentials dict, collecting all errors before returning.

    Keys this tool does not know are ignored, so a file written for an
    earlier version keeps working.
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

    user_errors, user_warnings = _validate_user_section(creds)
    errors.extend(user_errors)
    warnings.extend(user_warnings)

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

    if _backs_up_no_orders(creds):
        warnings.append(
            "user.compress_snapshots is false, so backups will hold no order "
            "snapshots: only compressed snapshots (.csv.gz) are copied to "
            "paths.backup_dir / paths.backup_dirs. Set compress_snapshots to "
            "true to have the orders backed up."
        )

    sched_errors, sched_warnings = _validate_schedule_section(creds)
    errors.extend(sched_errors)
    warnings.extend(sched_warnings)

    return CredentialValidation(ok=(len(errors) == 0), errors=errors, warnings=warnings)


def _backs_up_no_orders(creds: dict[str, Any]) -> bool:
    """
    Whether a backup destination is set while snapshots are uncompressed.

    The backup copies compressed snapshots only (an uncompressed one is a
    full copy of the canonical file rewritten every run), so this pairing
    produces backups that report success and contain no dated orders.
    """
    user = creds.get("user")
    if not (isinstance(user, dict) and user.get("compress_snapshots") is False):
        return False
    # Read from the raw settings: resolving the paths can raise (a "~name"
    # for a user that does not exist), and a warning must never be the
    # reason validation fails.
    paths_cfg = creds.get("paths")
    if not isinstance(paths_cfg, dict):
        return False
    listed = paths_cfg.get("backup_dirs")
    candidates = [paths_cfg.get("backup_dir")]
    candidates.extend(listed if isinstance(listed, list) else [])
    return any(isinstance(item, str) and item.strip() for item in candidates)


def load_credentials(path: Path | None = None) -> dict[str, Any]:
    p = path or credentials_path()
    return _read_json(p)
