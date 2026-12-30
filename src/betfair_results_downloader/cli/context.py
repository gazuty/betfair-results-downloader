"""What every command shares: argument types, credentials loading, logging."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


def configure_logging() -> None:
    """Send log lines to stderr in the one format every command uses."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s — %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )


def repo_root() -> Path:
    """
    The checkout this package runs from: the folder holding ``src/``.

    The scheduled jobs are installed to run from here and, unless
    ``schedule.log_dir`` says otherwise, to log into ``outputs/`` under it.
    """
    return Path(__file__).resolve().parents[3]


def mask(s: str | None) -> str:
    """
    Enough of a setting to recognise it by, never enough to help guess it:
    the first two characters of a value of eight or more, and its length.
    """
    if not s:
        return "<empty>"
    if len(s) < 8:
        return f"<set, {len(s)} characters>"
    return f"{s[:2]}… ({len(s)} characters)"


def positive_int(text: str) -> int:
    """argparse type: a whole number of one or more."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected a whole number, got {text!r}"
        ) from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, got {value}")
    return value


def hh_mm(text: str) -> str:
    """argparse type: a time of day as HH:MM, returned as given."""
    from ..config import parse_hh_mm

    try:
        parse_hh_mm(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return text.strip()


def hh_mm_list(text: str) -> list[str]:
    """argparse type: comma-separated times of day."""
    return [hh_mm(part) for part in text.split(",") if part.strip()]


def resolved_credentials_path():
    """
    The credentials path, or exit 2 when the pointer file to it is broken.

    A pointer that cannot be read is bad configuration like any other, and
    is reported the same way instead of as a traceback.
    """
    from ..secrets import CredentialsPointerError, credentials_path

    try:
        return credentials_path()
    except CredentialsPointerError as exc:
        print(f"FAIL: {exc}")
        sys.exit(2)


def load_creds_and_schedule(validate: bool = False):
    """
    Load credentials and parse schedule config; shared by the subcommands.

    With ``validate=True``, run the full credential validation (including the
    schedule section when ``schedule.enabled``) and exit 2 with the collected
    errors — download commands should fail fast on bad configuration rather
    than mid-run with a rawer error. Warnings are printed but not fatal.
    """
    from ..config import ConfigError, parse_schedule_config
    from ..secrets import load_credentials

    creds_path = resolved_credentials_path()
    if not creds_path.exists():
        print(f"FAIL: credentials file not found at {creds_path}")
        sys.exit(2)

    try:
        creds = load_credentials(creds_path)
    except Exception as e:
        print(f"FAIL: could not parse credentials.json: {type(e).__name__}: {e}")
        sys.exit(2)

    # Before anything reads a setting: every reader assumes an object.
    if not isinstance(creds, dict):
        print("FAIL: credentials.json must contain a JSON object.")
        sys.exit(2)

    if validate:
        from ..secrets import validate_credentials

        v = validate_credentials(creds)
        for warning in v.warnings:
            print(f"WARN: {warning}")
        if not v.ok:
            print("FAIL: invalid credentials/configuration:")
            for err in v.errors:
                print(f"  - {err}")
            sys.exit(2)

    try:
        schedule_cfg = parse_schedule_config(creds)
    except ConfigError as exc:
        print(f"FAIL: invalid configuration: {exc}")
        sys.exit(2)
    return creds, schedule_cfg
