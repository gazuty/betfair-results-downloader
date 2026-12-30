"""
Shared Azure SQL connection-string builder and connection-error wording.

Single source of truth for the ODBC connection options (encryption, trust,
timeout) used by ``azure_publish``, ``azure_remediation``,
``scheduler/state``, and the one-off scripts in ``scripts/``.
"""

from __future__ import annotations

import os
import sys
from typing import Any

DEFAULT_DRIVER = "ODBC Driver 18 for SQL Server"
DEFAULT_PORT = 1433

# What ODBC Driver 18 says when it cannot load an OpenSSL it supports.
_OPENSSL_LOAD_FAILURE = "OpenSSL library could not be loaded"
# The SQLSTATE of every failure to establish a connection.
_CONNECT_FAILURE_SQLSTATE = "08001"

# How the launchd installer's ``DYLD_LIBRARY_PATH`` ends: one Homebrew
# OpenSSL 3 directory. A value set for some other reason (a list of
# directories exported in a shell profile) is not that guard.
_GUARD_DIR_SUFFIX = "/opt/openssl@3/lib"

# Whether the driver has reported the OpenSSL load failure in this process.
# It names the cause on the first failed connection only; later attempts in
# the same process get the generic "Client unable to establish connection".
# A scheduled run connects for its checkpoint first and to publish second,
# so on 28 Nov 2026 the cause reached the log while every alert carried the
# generic text. Remembering the first answer lets the later error be
# explained too.
_openssl_load_failed = False


def _openssl_hint() -> str:
    """One sentence naming the cause and the fix, short enough for an alert."""
    guarded_dir = os.environ.get("DYLD_LIBRARY_PATH", "")
    is_guard = ":" not in guarded_dir and guarded_dir.rstrip("/").endswith(
        _GUARD_DIR_SUFFIX
    )
    if sys.platform == "darwin" and is_guard:
        # The job already looks in a directory of its own (see the launchd
        # installer), so the alias is not the cause and reinstalling the
        # job would change nothing: OpenSSL 3 itself has gone from there.
        return (
            f"the ODBC driver could not load OpenSSL 3 from {guarded_dir}, "
            f"where this job looks for it. Fix: `brew reinstall openssl@3`."
        )
    if sys.platform == "darwin":
        return (
            "the ODBC driver could not load OpenSSL 3 (Homebrew's `openssl` "
            "may now be a newer version). Fix: `brew link --force openssl@3` "
            "or reinstall the schedule jobs."
        )
    return (
        "the ODBC driver could not load OpenSSL 3. Fix: install OpenSSL 3 "
        "where the driver can find it."
    )


def explain_connect_error(exc: BaseException) -> str:
    """
    The text of a failed ``pyodbc.connect``, led by the cause when the cause
    is OpenSSL.

    The cause comes first because alerts keep only the start of an error
    (see ``error_text.brief_error``). An error that is not a connection
    failure, or one in a process where the driver never blamed OpenSSL, is
    returned unchanged.
    """
    # One process-wide flag: the driver names OpenSSL only on the first failed
    # connection, and later callers need to know it did.
    global _openssl_load_failed  # noqa: PLW0603
    text = str(exc)
    if _OPENSSL_LOAD_FAILURE in text:
        _openssl_load_failed = True
    elif not (_openssl_load_failed and _CONNECT_FAILURE_SQLSTATE in text):
        return text
    return f"{_openssl_hint()} Driver said: {text}"


def _quote(value: Any) -> str:
    """
    Brace-quote one ODBC connection-string value.

    ODBC treats ``;`` as the attribute separator and ``{}`` as the quoting
    mechanism, so a password like ``p;w}d`` spliced in raw would truncate
    the string or leak the remainder into the next attribute. Wrapping the
    value in braces with any ``}`` doubled makes every value safe verbatim.
    """
    return "{" + str(value).replace("}", "}}") + "}"


def build_conn_str(azsql: dict[str, Any]) -> str:
    """
    Build a pyodbc connection string from an ``azure_sql`` credentials block.

    Requires ``server``, ``database``, ``username``, and ``password``;
    ``driver`` and ``port`` fall back to defaults. Every configured value is
    brace-quoted, so passwords containing ``;``, ``}`` or spaces work.
    """
    driver = azsql.get("driver") or DEFAULT_DRIVER
    port = azsql.get("port", DEFAULT_PORT)
    server_with_port = f"{azsql['server']},{port}"
    return (
        f"DRIVER={_quote(driver)};"
        f"SERVER={_quote(server_with_port)};"
        f"DATABASE={_quote(azsql['database'])};"
        f"UID={_quote(azsql['username'])};"
        f"PWD={_quote(azsql['password'])};"
        "Encrypt=yes;"
        "TrustServerCertificate=no;"
        "Connection Timeout=30;"
    )
