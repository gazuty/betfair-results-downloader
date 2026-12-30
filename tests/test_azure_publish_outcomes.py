"""Tests for publish_to_azure_sql outcome semantics (attempted vs ok)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

import pandas as pd
import pytest

import betfair_results_downloader.azure_publish as azure_publish
from betfair_results_downloader.azure_publish import publish_to_azure_sql

CREDS = {
    "user": {"user_id": "TestUser", "db_user_id": "TestUser", "enable_azure_sql": True},
    "azure_sql": {
        "server": "srv.database.windows.net",
        "database": "DB",
        "username": "adm",
        "password": "pw",
        "driver": "ODBC Driver 18 for SQL Server",
    },
}

ROWS = [(Decimal("1.234"), Decimal("5.00"), "")]


class TestBlockedConfigurations:
    def test_missing_db_user_id_is_not_ok(self) -> None:
        result = publish_to_azure_sql(
            creds={"user": {}, "azure_sql": CREDS["azure_sql"]},
            rows_to_write=ROWS,
            dry_run=False,
        )
        assert result.attempted is False
        assert result.ok is False
        assert "db_user_id" in result.message

    def test_missing_pyodbc_reports_actionable_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(azure_publish, "pyodbc", None)
        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)
        assert result.attempted is False
        assert result.ok is False
        assert "pyodbc" in result.message


class TestFailureIsNotSuccess:
    def test_connection_error_yields_attempted_but_not_ok(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_pyodbc = MagicMock()
        fake_pyodbc.connect.side_effect = RuntimeError("login timeout")
        monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)

        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)

        assert result.attempted is True
        assert result.ok is False
        assert "Azure publish failed" in result.message


class TestDryRun:
    def test_dry_run_is_ok_but_not_attempted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_conn = MagicMock()
        fake_pyodbc = MagicMock()
        fake_pyodbc.connect.return_value = fake_conn
        monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)
        monkeypatch.setattr(
            azure_publish,
            "read_existing_marketresults",
            lambda conn, user: pd.DataFrame(
                columns=["UserID", "MarketID", "Profit", "Notes"]
            ),
        )

        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=True)

        assert result.attempted is False
        assert result.ok is True
        assert result.rows_to_insert == 1
        fake_conn.cursor.return_value.executemany.assert_not_called()


# From launchd.err.log on 28 Nov 2026 (see test_azure_common).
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
OPENSSL_CAUSE = "Azure publish failed: the ODBC driver could not load OpenSSL 3"


class TestOpenSslFailureIsNamed:
    def test_a_publish_that_is_the_first_connection_names_the_cause(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_pyodbc = MagicMock()
        fake_pyodbc.connect.side_effect = RuntimeError(OPENSSL_ERROR)
        monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)

        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)

        assert result.ok is False
        assert result.message.startswith(OPENSSL_CAUSE)

    def test_the_cause_seen_by_the_checkpoint_read_reaches_the_publish(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """
        A scheduled run in its real order: the checkpoint connection fails
        first and is told why, the publish connection fails second and is
        told nothing. The publish message is the one that reaches Slack.
        """
        import sys

        from betfair_results_downloader.scheduler import state

        fake_pyodbc = MagicMock()
        fake_pyodbc.connect.side_effect = [
            RuntimeError(OPENSSL_ERROR),
            RuntimeError(GENERIC_ERROR),
        ]
        monkeypatch.setitem(sys.modules, "pyodbc", fake_pyodbc)
        monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)

        with caplog.at_level("WARNING"):
            assert state._open_azure_connection(CREDS) is None
        assert "could not load OpenSSL 3" in caplog.text
        assert "falling back to CSV state" in caplog.text

        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)
        assert result.message.startswith(OPENSSL_CAUSE)
        assert result.message.endswith(GENERIC_ERROR)

    def test_a_generic_connection_failure_alone_is_not_blamed_on_openssl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_pyodbc = MagicMock()
        fake_pyodbc.connect.side_effect = RuntimeError(GENERIC_ERROR)
        monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)

        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)

        assert result.message == f"Azure publish failed: {GENERIC_ERROR}"

    def test_a_failure_after_connecting_is_not_blamed_on_openssl(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Once a connection is open OpenSSL has loaded, whatever an earlier
        # attempt in this process said and whatever the later error says.
        from betfair_results_downloader import azure_common

        monkeypatch.setattr(azure_common, "_openssl_load_failed", True)
        fake_pyodbc = MagicMock()
        fake_pyodbc.connect.return_value = MagicMock()
        monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)

        def dropped(conn, user):
            raise RuntimeError(GENERIC_ERROR)

        monkeypatch.setattr(azure_publish, "read_existing_marketresults", dropped)

        result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)

        assert result.message == f"Azure publish failed: {GENERIC_ERROR}"


def test_a_failing_rollback_does_not_hide_the_publish_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_conn = MagicMock()
    fake_conn.rollback.side_effect = RuntimeError("connection is dead")
    fake_pyodbc = MagicMock()
    fake_pyodbc.connect.return_value = fake_conn
    monkeypatch.setattr(azure_publish, "pyodbc", fake_pyodbc)

    def broken_read(conn, user):
        raise RuntimeError("communication link failure")

    monkeypatch.setattr(azure_publish, "read_existing_marketresults", broken_read)

    result = publish_to_azure_sql(creds=CREDS, rows_to_write=ROWS, dry_run=False)

    assert result.ok is False
    assert "communication link failure" in result.message
    fake_conn.close.assert_called_once()
