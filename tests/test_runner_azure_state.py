"""
A failed Azure checkpoint write must downgrade the run -- but only when Azure
is actually configured. CSV-only is a supported setup, and alerting on every
successful run of it would be worse than the silence it replaces.
"""

from __future__ import annotations

from betfair_results_downloader.scheduler.runner import (
    RunResult,
    apply_azure_state_outcome,
    azure_state_configured,
)

SERVER = {"server": "x.database.windows.net"}
CONFIGURED = {"user": {"enable_azure_sql": True}, "azure_sql": SERVER}
CSV_ONLY = {"azure_sql": {}}
# The documented example copied as is: a server named, Azure left switched off.
SWITCHED_OFF = {"user": {"enable_azure_sql": False}, "azure_sql": SERVER}


def _success() -> RunResult:
    return RunResult(ok=True, status="success", message="1,234 rows")


def test_csv_only_setup_is_not_treated_as_a_failure() -> None:
    """upsert returns False when Azure was never configured; that is fine."""
    assert azure_state_configured(CSV_ONLY) is False

    result = apply_azure_state_outcome(_success(), CSV_ONLY, state_written=False)

    assert result.status == "success"
    assert result.errors == []


def test_configured_azure_that_fails_downgrades_to_partial() -> None:
    result = apply_azure_state_outcome(_success(), CONFIGURED, state_written=False)

    assert result.status == "partial"
    assert "repeat this window" in result.errors[0]
    assert "repeat this window" in result.message


def test_configured_azure_that_succeeds_is_untouched() -> None:
    result = apply_azure_state_outcome(_success(), CONFIGURED, state_written=True)

    assert result.status == "success"
    assert result.errors == []


def test_a_named_server_with_azure_switched_off_is_csv_only() -> None:
    """
    ``azure_sql.server`` alone used to count as configured, so a setup with
    Azure off read and wrote the checkpoint table and alerted on every run
    that could not reach it.
    """
    assert azure_state_configured(SWITCHED_OFF) is False
    assert azure_state_configured({"azure_sql": SERVER}) is False

    result = apply_azure_state_outcome(_success(), SWITCHED_OFF, state_written=False)

    assert result.status == "success"
    assert result.errors == []


def test_azure_switched_off_opens_no_connection(monkeypatch) -> None:
    import sys
    from unittest.mock import MagicMock

    from betfair_results_downloader.scheduler import state

    fake_pyodbc = MagicMock()
    monkeypatch.setitem(sys.modules, "pyodbc", fake_pyodbc)

    assert state._open_azure_connection(SWITCHED_OFF) is None
    assert (
        state.read_schedule_state({**SWITCHED_OFF, "user": {"db_user_id": "u"}}) is None
    )
    fake_pyodbc.connect.assert_not_called()


def test_missing_azure_section_entirely() -> None:
    assert azure_state_configured({}) is False
    assert apply_azure_state_outcome(_success(), {}, False).status == "success"


def test_downgraded_run_is_no_longer_success_for_marker_purposes() -> None:
    """
    The success markers are written only while status == "success". A
    downgraded run exits 1, alerts, and is recorded as partial, so a success
    marker for the same day would contradict every other signal.
    """
    result = apply_azure_state_outcome(_success(), CONFIGURED, state_written=False)
    assert result.status != "success"

    still_ok = apply_azure_state_outcome(_success(), CONFIGURED, state_written=True)
    assert still_ok.status == "success"
