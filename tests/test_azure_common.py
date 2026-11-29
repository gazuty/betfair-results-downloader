"""
ODBC connection-string escaping.

ODBC treats ";" as the attribute separator and braces as quoting, so a
password containing either -- perfectly legal for Azure SQL -- would
truncate the connection string or leak its remainder into the next
attribute. Every configured value is brace-quoted with "}" doubled.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from betfair_results_downloader import azure_common
from betfair_results_downloader.azure_common import (
    DEFAULT_DRIVER,
    build_conn_str,
    explain_connect_error,
)
from betfair_results_downloader.error_text import brief_error


def _azsql(**overrides) -> dict:
    base = {
        "server": "myserver.database.windows.net",
        "database": "BettingResults",
        "username": "sqladmin",
        "password": "hunter2",
    }
    base.update(overrides)
    return base


def test_plain_values_are_brace_quoted() -> None:
    conn = build_conn_str(_azsql())
    assert "SERVER={myserver.database.windows.net,1433};" in conn
    assert "DATABASE={BettingResults};" in conn
    assert "UID={sqladmin};" in conn
    assert "PWD={hunter2};" in conn
    assert f"DRIVER={{{DEFAULT_DRIVER}}};" in conn


def test_semicolon_in_password_cannot_split_the_string() -> None:
    conn = build_conn_str(_azsql(password="p;w=d rest"))
    assert "PWD={p;w=d rest};" in conn


def test_closing_brace_in_password_is_doubled() -> None:
    conn = build_conn_str(_azsql(password="p}w{d"))
    assert "PWD={p}}w{d};" in conn


def test_driver_and_port_fall_back_to_defaults() -> None:
    conn = build_conn_str(_azsql())
    assert DEFAULT_DRIVER in conn
    assert ",1433};" in conn
    conn2 = build_conn_str(_azsql(driver="Custom Driver 1", port=14330))
    assert "DRIVER={Custom Driver 1};" in conn2
    assert ",14330};" in conn2


def test_scripts_use_the_shared_builder() -> None:
    """The duplicated builders in scripts/ are gone for good."""
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    for name in ("azure_create_schedulestate.py", "azure_upgrade_schedulestate.py"):
        text = (scripts_dir / name).read_text(encoding="utf-8")
        assert "_build_conn_str" not in text, f"{name} still has a local builder"
        assert (
            "from betfair_results_downloader.azure_common import build_conn_str" in text
        )


# ---------------------------------------------------------------------------
# explain_connect_error
# ---------------------------------------------------------------------------

# Both texts are from launchd.err.log on 28 Nov 2026: the first connection of
# a run named the cause, every later one in the same process did not.
OPENSSL_ERROR = (
    "('08001', '[08001] [Microsoft][ODBC Driver 18 for SQL Server]SSL Provider: "
    "[OpenSSL library could not be loaded, make sure OpenSSL 1.0, 1.1, or 3.0 "
    "is installed] (-1) (SQLDriverConnect)')"
)
GENERIC_ERROR = (
    "('08001', '[08001] [Microsoft][ODBC Driver 18 for SQL Server]Client unable "
    "to establish connection. For solutions related to encryption errors, see "
    "https://go.microsoft.com/fwlink/?linkid=2226722 (0) (SQLDriverConnect)')"
)


def test_an_openssl_failure_leads_with_the_cause_and_keeps_the_driver_text() -> None:
    text = explain_connect_error(RuntimeError(OPENSSL_ERROR))
    assert text.startswith("the ODBC driver could not load OpenSSL 3")
    assert text.endswith(f"Driver said: {OPENSSL_ERROR}")


def test_a_generic_failure_is_left_alone_when_openssl_was_never_blamed() -> None:
    # A firewall or a paused database gives the same generic text; naming
    # OpenSSL there would send the reader the wrong way.
    assert explain_connect_error(RuntimeError(GENERIC_ERROR)) == GENERIC_ERROR


def test_a_generic_failure_after_an_openssl_one_is_explained_too() -> None:
    explain_connect_error(RuntimeError(OPENSSL_ERROR))
    text = explain_connect_error(RuntimeError(GENERIC_ERROR))
    assert text.startswith("the ODBC driver could not load OpenSSL 3")
    assert text.endswith(f"Driver said: {GENERIC_ERROR}")


def test_an_error_that_is_not_a_connection_failure_is_never_relabelled() -> None:
    explain_connect_error(RuntimeError(OPENSSL_ERROR))
    other = "('42S02', \"[42S02] Invalid object name 'MarketResults'\")"
    assert explain_connect_error(RuntimeError(other)) == other


def test_the_fix_survives_the_cut_an_alert_makes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The runner wraps the publish message in a RuntimeError and alerts with
    # brief_error, which keeps 200 characters: the command must be inside.
    monkeypatch.setattr(azure_common.sys, "platform", "darwin")
    message = (
        f"Azure publish failed: {explain_connect_error(RuntimeError(OPENSSL_ERROR))}"
    )
    alert = brief_error(RuntimeError(message))
    assert "brew link --force openssl@3" in alert
    assert "reinstall the schedule jobs" in alert


def test_the_hint_names_homebrew_only_on_macos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(azure_common.sys, "platform", "linux")
    text = explain_connect_error(RuntimeError(OPENSSL_ERROR))
    assert text.startswith("the ODBC driver could not load OpenSSL 3")
    assert "brew" not in text and "Homebrew" not in text


def _alert_for_an_openssl_failure() -> str:
    """The alert text, shortened the way the runner shortens it."""
    explained = explain_connect_error(RuntimeError(OPENSSL_ERROR))
    return brief_error(RuntimeError(f"Azure publish failed: {explained}"))


def test_a_job_already_pointed_at_openssl_3_is_not_told_to_reinstall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # With the setting in place the alias is not the cause, and reinstalling
    # the job would write the same setting: OpenSSL 3 has gone from there.
    guarded = "/opt/homebrew/opt/openssl@3/lib"
    monkeypatch.setattr(azure_common.sys, "platform", "darwin")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", guarded)
    alert = _alert_for_an_openssl_failure()
    assert f"could not load OpenSSL 3 from {guarded}" in alert
    assert "brew reinstall openssl@3" in alert
    assert "reinstall the schedule jobs" not in alert
    assert "brew link" not in alert


@pytest.mark.parametrize(
    "value",
    [
        # Exported in a shell profile for something else entirely.
        "/usr/local/lib",
        # A list that happens to include it is still not the installer's,
        # wherever in the list it comes.
        "/opt/homebrew/opt/openssl@3/lib:/usr/local/lib",
        "/usr/local/lib:/opt/homebrew/opt/openssl@3/lib",
    ],
)
def test_a_library_path_that_is_not_the_guard_keeps_the_ordinary_hint(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    # Here the alias may well be the cause, and `brew link` the fix; a long
    # value must not push the fix past the cut either.
    monkeypatch.setattr(azure_common.sys, "platform", "darwin")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", value)
    alert = _alert_for_an_openssl_failure()
    assert "brew link --force openssl@3" in alert
    assert "brew reinstall" not in alert


def test_the_setting_changes_the_hint_only_on_macos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(azure_common.sys, "platform", "linux")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/somewhere/opt/openssl@3/lib")
    text = explain_connect_error(RuntimeError(OPENSSL_ERROR))
    assert "/somewhere" not in text and "brew" not in text
