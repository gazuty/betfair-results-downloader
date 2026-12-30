"""
Settings are read strictly, and bad settings stop a command with exit 2.

The gates that allow a database write used to be read with ``bool()``, which
takes the string ``"false"`` as true; numbers were read with ``int()``, which
tracebacks on null; and most commands met a bad value mid-run. These tests
hold the three layers: the readers, the collected validation, and the CLI.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from betfair_results_downloader import secrets
from betfair_results_downloader.cli import main
from betfair_results_downloader.cli.context import mask
from betfair_results_downloader.config import (
    ConfigError,
    ScheduleConfig,
    parse_schedule_config,
    parse_user_settings,
    read_bool,
    read_int,
)
from betfair_results_downloader.scheduler.runner import (
    RunResult,
    _azure_publish_allowed,
)
from betfair_results_downloader.secrets import (
    CredentialsPointerError,
    validate_credentials,
)

OPEN_SCHEDULE = ScheduleConfig(publish_to_azure=True, allow_azure_publish=True)


def _valid(tmp_path: Path, **sections: Any) -> dict[str, Any]:
    """A credentials dict that passes validation, plus the given sections."""
    return {
        "betfair": {"username": "u", "password": "p", "app_key": "k"},
        "paths": {"results_csv_dir": str(tmp_path)},
        **sections,
    }


AZURE = {"server": "s", "database": "d", "username": "n", "password": "w"}


# --- readers ---------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "true", 0, 1, "", [], {}])
def test_a_flag_must_be_a_json_boolean(value: Any) -> None:
    with pytest.raises(ConfigError, match=r"user\.dry_run must be true or false"):
        read_bool({"dry_run": value}, "dry_run", True, where="user")


def test_an_absent_or_null_flag_takes_its_default() -> None:
    assert read_bool({}, "dry_run", True, where="user") is True
    assert read_bool({"dry_run": None}, "dry_run", True, where="user") is True
    assert read_bool({"dry_run": False}, "dry_run", True, where="user") is False


@pytest.mark.parametrize("value", ["30", 30.0, True, [], "many"])
def test_a_number_must_be_a_whole_number(value: Any) -> None:
    with pytest.raises(ConfigError, match=r"schedule\.chunk_days must be a whole"):
        read_int({"chunk_days": value}, "chunk_days", 30, where="schedule")


def test_an_absent_or_null_number_takes_its_default() -> None:
    assert read_int({}, "chunk_days", 30, where="schedule") == 30
    assert read_int({"chunk_days": None}, "chunk_days", 30, where="schedule") == 30


def test_sections_must_be_objects() -> None:
    with pytest.raises(ConfigError, match="schedule must be an object"):
        parse_schedule_config({"schedule": ["06:00"]})
    with pytest.raises(ConfigError, match="user must be an object"):
        parse_user_settings({"user": "me"})
    with pytest.raises(ConfigError, match="retry_times must be a list"):
        parse_schedule_config({"schedule": {"retry_times": "09:00"}})


# --- the four gates --------------------------------------------------------


def test_all_four_gates_open_allows_a_publish() -> None:
    creds = {"user": {"enable_azure_sql": True, "dry_run": False}}
    assert _azure_publish_allowed(creds, OPEN_SCHEDULE) is True


@pytest.mark.parametrize(
    "user",
    [
        {"enable_azure_sql": True},  # dry_run absent: closed by default
        {"enable_azure_sql": True, "dry_run": None},  # null used to open it
        {"dry_run": False},  # enable absent
        {},
    ],
)
def test_an_absent_or_null_gate_is_closed(user: dict[str, Any]) -> None:
    assert _azure_publish_allowed({"user": user}, OPEN_SCHEDULE) is False


@pytest.mark.parametrize(
    "user",
    [
        {"enable_azure_sql": "false", "dry_run": False},
        {"enable_azure_sql": True, "dry_run": "true"},
        {"enable_azure_sql": 1, "dry_run": 0},
    ],
)
def test_a_gate_that_is_not_a_boolean_never_opens(user: dict[str, Any]) -> None:
    # "false" is a non-empty string, so bool() read it as true and published.
    with pytest.raises(ConfigError):
        _azure_publish_allowed({"user": user}, OPEN_SCHEDULE)


# --- collected validation --------------------------------------------------


def test_a_string_gate_is_reported_as_an_error(tmp_path: Path) -> None:
    result = validate_credentials(_valid(tmp_path, user={"enable_azure_sql": "false"}))
    assert not result.ok
    assert any(
        "user.enable_azure_sql must be true or false" in e for e in result.errors
    )


def test_a_string_schedule_flag_is_reported_not_raised(tmp_path: Path) -> None:
    result = validate_credentials(
        _valid(tmp_path, schedule={"allow_azure_publish": "yes"})
    )
    assert any("schedule.allow_azure_publish" in e for e in result.errors)


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("schedule", "max_backfill_days", 0),  # every run an empty success
        ("schedule", "max_backfill_days", -3),
        ("schedule", "max_backfill_days", 366),
        ("schedule", "chunk_days", 0),  # a window that never advances
        ("schedule", "chunk_days", 91),
        ("schedule", "min_overlap_hours", -1),
        ("user", "snapshot_retention_days", -1),
        ("user", "canonical_archive_months", -1),
    ],
)
@pytest.mark.parametrize("enabled", [False, True])
def test_impossible_values_are_errors_whether_or_not_schedule_is_enabled(
    tmp_path: Path, section: str, key: str, value: Any, enabled: bool
) -> None:
    creds = _valid(tmp_path, schedule={"enabled": enabled})
    creds[section] = {**creds.get(section, {}), key: value}
    result = validate_credentials(creds)
    assert any(f"{section}.{key}" in e for e in result.errors), result.errors


def test_zero_still_switches_pruning_and_archival_off(tmp_path: Path) -> None:
    # Documented settings: 0 keeps every snapshot, 0 never archives. A
    # "must be 1 or more" rule would stop a working setup and steer its
    # owner into deleting snapshots.
    creds = _valid(
        tmp_path, user={"snapshot_retention_days": 0, "canonical_archive_months": 0}
    )
    assert validate_credentials(creds).ok


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("primary_time", "99:99"),
        ("primary_time", "7:00"),
        ("retry_times", ["09:00", "25:00"]),
    ],
)
def test_a_bad_job_time_warns_a_download_and_fails_an_enabled_schedule(
    tmp_path: Path, key: str, value: Any
) -> None:
    # Only `schedule install` reads the times. A download must not stop over
    # a value it never uses; an enabled schedule must not start with one.
    off = validate_credentials(_valid(tmp_path, schedule={key: value}))
    assert off.ok, off.errors
    assert any(f"schedule.{key}" in w for w in off.warnings)

    on = validate_credentials(_valid(tmp_path, schedule={key: value, "enabled": True}))
    assert any(f"schedule.{key}" in e for e in on.errors)


@pytest.mark.parametrize("action", ["install", "install-retry"])
def test_schedule_install_refuses_a_bad_time_in_the_file(
    secrets_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    action: str,
) -> None:
    from unittest.mock import MagicMock

    installer = MagicMock()
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer",
        lambda: installer,
    )
    _write_creds(secrets_home, _valid(tmp_path, schedule={"primary_time": "25:00"}))

    assert main(["schedule", action]) == 2
    assert "schedule.primary_time must be a time as HH:MM" in capsys.readouterr().out
    installer.install.assert_not_called()
    installer.install_retry.assert_not_called()


def test_schedule_install_time_flag_replaces_a_bad_time_in_the_file(
    secrets_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    installer = MagicMock()
    installer.install.return_value = {"ok": True, "message": "installed"}
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.installers.get_installer",
        lambda: installer,
    )
    _write_creds(secrets_home, _valid(tmp_path, schedule={"primary_time": "25:00"}))

    assert main(["schedule", "install", "--time", "07:00"]) == 0
    assert installer.install.call_args.kwargs["schedule_cfg"].primary_time == "07:00"


def test_a_numeric_db_user_id_is_refused_before_the_download(tmp_path: Path) -> None:
    creds = _valid(tmp_path, user={"db_user_id": 12345})
    result = validate_credentials(creds)
    assert any("user.db_user_id must be text" in e for e in result.errors)


def test_defaults_and_unknown_keys_pass(tmp_path: Path) -> None:
    # A file written for an earlier version carries keys nothing reads now.
    creds = _valid(
        tmp_path,
        user={"days": 3, "include_horses": True, "user_id": "x"},
        schedule={"history_file": "", "min_coverage_overlap_days": 1},
        google_sheets={"anything": 1},
    )
    result = validate_credentials(creds)
    assert result.ok, result.errors


def test_open_gates_without_db_user_id_is_an_error(tmp_path: Path) -> None:
    creds = _valid(
        tmp_path,
        user={"enable_azure_sql": True, "dry_run": False, "user_id": "fallback"},
        azure_sql=AZURE,
        schedule={"allow_azure_publish": True},
    )
    result = validate_credentials(creds)
    assert any("user.db_user_id" in e for e in result.errors)

    creds["user"]["db_user_id"] = "me"
    assert validate_credentials(creds).ok


def test_a_closed_gate_does_not_demand_db_user_id(tmp_path: Path) -> None:
    creds = _valid(
        tmp_path,
        user={"enable_azure_sql": True, "dry_run": True},
        azure_sql=AZURE,
        schedule={"allow_azure_publish": True},
    )
    result = validate_credentials(creds)
    assert result.ok, result.errors
    assert any("dry_run=true" in w for w in result.warnings)


# --- the pointer file ------------------------------------------------------


@pytest.fixture
def secrets_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "secrets"
    home.mkdir()
    monkeypatch.setattr(secrets, "secrets_dir", lambda: home)
    return home


def test_no_pointer_means_the_repo_default(secrets_home: Path) -> None:
    assert secrets.get_credentials_path() == secrets_home / "credentials.json"


def test_an_explicitly_empty_pointer_path_means_the_default(secrets_home: Path) -> None:
    (secrets_home / "credentials.location.json").write_text(
        '{"path": ""}', encoding="utf-8"
    )
    assert secrets.get_credentials_path() == secrets_home / "credentials.json"


def test_a_pointer_is_followed(secrets_home: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere" / "credentials.json"
    (secrets_home / "credentials.location.json").write_text(
        json.dumps({"path": str(target)}), encoding="utf-8"
    )
    assert secrets.get_credentials_path() == target.resolve()


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        '["a list"]',
        '"a string"',
        "{}",
        '{"pth": "/somewhere/credentials.json"}',  # a mistyped key
        '{"path": null}',
        '{"path": 7}',
        '{"path": "~no-such-user-here/credentials.json"}',
    ],
)
def test_a_broken_pointer_is_an_error_not_a_silent_fallback(
    secrets_home: Path, text: str
) -> None:
    # Falling back would run the tool against a different credentials file
    # from the one the user chose, without a word.
    (secrets_home / "credentials.location.json").write_text(text, encoding="utf-8")
    with pytest.raises(CredentialsPointerError, match=r"credentials\.location\.json"):
        secrets.get_credentials_path()


# --- the CLI ---------------------------------------------------------------


def _write_creds(secrets_home: Path, creds: Any) -> None:
    (secrets_home / "credentials.json").write_text(json.dumps(creds), encoding="utf-8")


@pytest.mark.parametrize(
    "argv",
    [
        ["backfill", "--from", "2026-01-01", "--to", "2026-01-02"],
        ["schedule", "status"],
        ["export-market-results"],
        ["audit"],
    ],
)
def test_a_broken_pointer_exits_2_from_any_command(
    secrets_home: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    (secrets_home / "credentials.location.json").write_text("{", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert "credentials.location.json" in capsys.readouterr().out


@pytest.mark.parametrize(
    "schedule",
    [{"max_backfill_days": "ninety"}, {"allow_azure_publish": "true"}, ["06:00"]],
)
def test_a_bad_schedule_value_exits_2_without_validation(
    secrets_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    schedule: Any,
) -> None:
    # `schedule status` loads settings without the full validation; the bad
    # value used to surface as a ValueError traceback and exit 1.
    _write_creds(secrets_home, _valid(tmp_path, schedule=schedule))
    with pytest.raises(SystemExit) as exit_info:
        main(["schedule", "status"])
    assert exit_info.value.code == 2
    assert "FAIL: invalid configuration: schedule" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        ["schedule", "status"],  # loads settings without validation
        ["backfill", "--from", "2026-01-01", "--to", "2026-01-02"],  # with it
        ["racecard"],
    ],
)
def test_credentials_that_are_not_an_object_exit_2(
    secrets_home: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    _write_creds(secrets_home, ["not", "an", "object"])
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert "must contain a JSON object" in capsys.readouterr().out


def test_export_without_a_results_dir_exits_2(
    secrets_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_creds(secrets_home, {"betfair": {}})
    assert main(["export-market-results"]) == 2
    assert "paths.results_csv_dir is not configured" in capsys.readouterr().out


def _backfill_returning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, result: RunResult
) -> int:
    monkeypatch.setattr(
        "betfair_results_downloader.cli.context.load_creds_and_schedule",
        lambda validate=False: (_valid(tmp_path), ScheduleConfig()),
    )
    monkeypatch.setattr(
        "betfair_results_downloader.scheduler.runner.run_backfill",
        lambda *_args, **_kwargs: result,
    )
    return main(["backfill", "--from", "2026-01-01", "--to", "2026-01-02"])


def test_backfill_success_exits_0(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = RunResult(ok=True, status="success", message="10 rows")
    assert _backfill_returning(monkeypatch, tmp_path, result) == 0
    assert capsys.readouterr().out.startswith("OK (success)")


def test_backfill_partial_exits_1_and_lists_what_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A partial result is "CSV written, Azure publish failed". It printed
    # OK and exited 0, so a script chaining on the exit code carried on.
    result = RunResult(
        ok=True,
        status="partial",
        message="CSV written. Azure publish failed.",
        errors=["Azure publish failed: timeout"],
    )
    assert _backfill_returning(monkeypatch, tmp_path, result) == 1
    out = capsys.readouterr().out
    assert out.startswith("PARTIAL (partial)")
    assert "  - Azure publish failed: timeout" in out


def test_backfill_failure_exits_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = RunResult(ok=False, status="failed", message="login refused")
    assert _backfill_returning(monkeypatch, tmp_path, result) == 1
    assert capsys.readouterr().out.startswith("FAIL (failed)")


@pytest.mark.parametrize(
    "argv",
    [
        ["schedule", "install", "--time", "25:00"],
        ["schedule", "install", "--time", "7am"],
        ["schedule", "install", "--retries", "09:00,99:99"],
        ["schedule", "logs", "--tail", "0"],
        ["schedule", "logs", "--tail", "-5"],
        ["audit", "--window", "-1"],
        ["audit", "--window", "ten"],
    ],
)
def test_impossible_arguments_are_refused_before_anything_runs(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 2
    assert "error: argument" in capsys.readouterr().err


def test_backfill_help_says_the_dates_are_utc_days(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for command in ("backfill", "backfill-commission"):
        with pytest.raises(SystemExit):
            main([command, "--help"])
        assert capsys.readouterr().out.count("a UTC day") == 2


# --- what is printed -------------------------------------------------------


def test_mask_shows_two_characters_at_most() -> None:
    assert mask(None) == "<empty>"
    assert mask("") == "<empty>"
    assert mask("abc") == "<set, 3 characters>"
    masked = mask("an-app-key-1234")
    assert masked == "an… (15 characters)"
    assert "1234" not in masked


# --- Slack settings --------------------------------------------------------


def test_a_damaged_slack_file_is_named_as_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from betfair_results_downloader import slack_notify

    damaged = tmp_path / "slack.json"
    damaged.write_text('{"bot_token": "xoxb-1", "channel": ', encoding="utf-8")
    monkeypatch.setattr(slack_notify, "LOCAL_SLACK_CONFIG", str(damaged))

    # It used to say only "no slack bot_token", which sends the reader to
    # look for a missing token in a file that has one.
    with pytest.raises(slack_notify.SlackNotConfigured, match="is not valid JSON"):
        slack_notify.load_slack_config({})

    # A working embedded section still posts: the damaged file is not fatal.
    embedded = {"slack": {"bot_token": "xoxb-2", "channel": "C1"}}
    assert slack_notify.load_slack_config(embedded) == ("xoxb-2", "C1")


@pytest.mark.parametrize("token", ["xoxb-1\nX-Injected: 1", "xoxb 1", "xoxb-1\r\nx"])
def test_a_token_with_whitespace_inside_is_refused_without_being_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    from betfair_results_downloader import slack_notify

    monkeypatch.setattr(slack_notify, "LOCAL_SLACK_CONFIG", str(tmp_path / "none"))
    with pytest.raises(slack_notify.SlackNotConfigured) as raised:
        slack_notify.load_slack_config({"slack": {"bot_token": token, "channel": "C"}})
    assert "space or line break" in str(raised.value)
    assert "xoxb" not in str(raised.value)


# --- the unattended job announces these ------------------------------------


@pytest.fixture
def slack_posts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace only the HTTP post, so the CLI's own announcing code runs."""
    from betfair_results_downloader import slack_notify

    sent: list[str] = []
    monkeypatch.setattr(
        slack_notify, "post_message", lambda text, creds=None: sent.append(text)
    )
    return sent


def test_run_announces_a_broken_pointer(
    secrets_home: Path, slack_posts: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    (secrets_home / "credentials.location.json").write_text("{", encoding="utf-8")

    with pytest.raises(SystemExit) as exit_info:
        main(["run"])

    assert exit_info.value.code == 2
    assert len(slack_posts) == 1
    assert "credentials.location.json" in slack_posts[0]


def test_run_announces_a_gate_that_is_not_a_boolean(
    secrets_home: Path,
    tmp_path: Path,
    slack_posts: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    creds = _valid(tmp_path, user={"enable_azure_sql": True, "dry_run": "false"})
    _write_creds(secrets_home, creds)

    with pytest.raises(SystemExit) as exit_info:
        main(["run"])

    assert exit_info.value.code == 2
    assert len(slack_posts) == 1
    assert "user.dry_run must be true or false" in slack_posts[0]


def test_uncompressed_snapshots_with_a_backup_destination_is_warned(
    tmp_path: Path,
) -> None:
    """The backup copies only compressed snapshots, so this backs up no orders."""
    creds = _valid(tmp_path, user={"compress_snapshots": False})
    creds["paths"]["backup_dirs"] = [str(tmp_path / "backup")]
    result = validate_credentials(creds)
    assert result.ok
    assert any("no order snapshots" in w for w in result.warnings)


@pytest.mark.parametrize(
    ("user", "backup_dirs"),
    [
        ({"compress_snapshots": False}, []),
        ({"compress_snapshots": True}, ["/somewhere/backup"]),
        ({}, ["/somewhere/backup"]),
    ],
)
def test_no_backup_warning_without_both_halves(
    tmp_path: Path, user: dict[str, Any], backup_dirs: list[str]
) -> None:
    creds = _valid(tmp_path, user=user)
    creds["paths"]["backup_dirs"] = backup_dirs
    result = validate_credentials(creds)
    assert not any("no order snapshots" in w for w in result.warnings)


def test_the_backup_warning_never_fails_validation_on_an_unresolvable_path(
    tmp_path: Path,
) -> None:
    """Expanding "~name" for an unknown user raises; the warning must not."""
    creds = _valid(tmp_path, user={"compress_snapshots": False})
    creds["paths"]["backup_dirs"] = ["~no-such-user-here/backup"]
    result = validate_credentials(creds)
    assert any("no order snapshots" in w for w in result.warnings)
