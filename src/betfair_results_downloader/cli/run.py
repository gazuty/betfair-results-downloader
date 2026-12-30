"""The ``run`` and ``retry`` commands: one scheduled download and its alerts."""

from __future__ import annotations

import argparse
from functools import partial

from . import context, notify


def cmd_run(args: argparse.Namespace) -> int:
    """
    Run one scheduled download.

    Validates credentials, computes the backfill window via gap detection
    (Azure checkpoint → CSV fallback → cold start), downloads/enriches/
    writes CSV, and optionally publishes to Azure SQL (four-gate model).

    Exit codes: 0=success, 1=failure, 2=bad configuration.
    """
    context.configure_logging()

    # The scheduled job is unattended: a failure that only reaches
    # launchd.err.log is a failure nobody sees. Announce every non-success
    # outcome, including a credentials load that exits before the run starts.
    try:
        creds, schedule_cfg = notify.load_creds_for_report(
            args, validate=True, context="scheduled run"
        )
    except SystemExit:
        # A run that never started is still a failed attempt, and the hourly
        # retry only knows about attempts in the history. A credentials file
        # on a cloud-synced disk can be unreadable at 06:00 and fine an hour
        # later. Without the configuration the log directory is unknown, so
        # the record goes to the default one; an installation with a custom
        # schedule.log_dir gets no retry for this failure.
        from ..scheduler.runner import _resolve_repo_root
        from ..scheduler.state import append_run_history

        append_run_history(
            str(_resolve_repo_root() / "outputs"),
            {
                "status": "failed",
                "message": "Scheduled run could not load its configuration.",
                "retry_wanted": True,
            },
        )
        raise

    return _run_and_announce(args, creds, schedule_cfg)


def _retry_job_ready() -> bool:
    """True when the hourly retry job is installed and loaded in launchd."""
    try:
        from ..scheduler.installers import get_installer

        status = get_installer().retry_status()
    except Exception:
        # No installer on this platform, or launchctl unavailable.
        return False
    return bool(status.get("installed") and status.get("loaded"))


def _log_dir_for_retries(creds: dict, schedule_cfg) -> str | None:
    """
    Where the run history lives, for wording the alert. Nothing here may
    stop a run: when it cannot be resolved the reason is printed and the
    alert goes out without a failure count.
    """
    try:
        from ..scheduler.runner import _resolve_log_dir

        return str(_resolve_log_dir(creds, schedule_cfg))
    except Exception as exc:
        print(f"WARN: could not locate the run history for retries ({exc}).")
        return None


def _retry_note(failures: int, retry_job_ready: bool, recorded: bool = True) -> str:
    """What happens next after a run that asked for a retry."""
    from ..scheduler.retry import MAX_FAILURES_IN_A_ROW

    if not recorded:
        # The retry job's only state is the run history. A promise of a
        # retry here would be one nothing is going to keep.
        return (
            "This attempt could not be written to run_history.jsonl (see the "
            "log), so it cannot be counted. Hourly retries stand down while the "
            "history cannot be written; the next attempt is the next scheduled run."
        )
    if failures >= MAX_FAILURES_IN_A_ROW:
        return (
            f"That is {failures} failures in a row: hourly retries have stopped. "
            f"The next attempt is the next scheduled run."
        )
    if not retry_job_ready:
        return (
            f"Failure {failures} of {MAX_FAILURES_IN_A_ROW} in a row. The hourly "
            f"retry job is not installed and loaded (schedule install-retry), so "
            f"the next attempt is the next scheduled run."
        )
    return (
        f"Failure {failures} of {MAX_FAILURES_IN_A_ROW} in a row; it will be "
        f"retried on the hour."
    )


def _run_and_announce(
    args: argparse.Namespace, creds: dict, schedule_cfg, *, retry: bool = False
) -> int:
    """
    Run the scheduled pipeline once and announce the outcome; shared by
    ``run`` and ``retry``.

    Every non-success outcome reaches Slack, shortened, with a line saying
    whether and when it will be retried. A success that follows failures
    is announced once, so the last word in the channel is not a failure.

    The failure counts are read from the history after this attempt has
    recorded itself, never before: two attempts can overlap, and each must
    count what the other has already written.

    Exit codes: 0=success (or a retry that stood down), 1=failure.
    """
    from ..error_text import brief_error
    from ..scheduler.retry import (
        KIND_RETRY,
        KIND_SCHEDULED,
        claim_attempt,
        failures_before_latest,
        failures_in_a_row,
    )
    from ..scheduler.runner import run_scheduled
    from ..scheduler.state import append_run_history

    post = getattr(args, "post_slack", True)
    log_dir = _log_dir_for_retries(creds, schedule_cfg)

    def failures_now() -> int:
        # Including this attempt. With no history to read, this attempt is
        # the only failure known.
        return max(failures_in_a_row(log_dir), 1) if log_dir else 1

    import uuid

    # Ties this attempt's records together in the history: a retry's claim
    # and its outcome are one attempt, whatever is written between them.
    attempt_id = uuid.uuid4().hex
    claimed = False

    def claim(history_dir: str) -> bool:
        # Called by run_scheduled once it holds the pipeline lock.
        nonlocal claimed
        decision = claim_attempt(history_dir, attempt_id)
        if not decision.run:
            print(decision.reason)
        claimed = decision.run
        return decision.run

    def counted(outcome_recorded: bool) -> bool:
        # A retry's claim is already on disk and counts as the failure even
        # if its outcome could not be written after it, so the hourly job
        # will see it. Only an attempt with no record at all is uncounted.
        return outcome_recorded or claimed

    try:
        if retry and log_dir:
            result = run_scheduled(
                creds,
                schedule_cfg,
                claim=partial(claim, log_dir),
                attempt_id=attempt_id,
            )
        else:
            result = run_scheduled(creds, schedule_cfg, attempt_id=attempt_id)
    except Exception as exc:
        # Not everything reaches _run_pipeline's RunResult conversion: a
        # malformed optional section (a `paths` that is a string, say) passes
        # validation and then raises during gap detection. Announcing by
        # default means nothing may exit on a traceback.
        import logging

        logging.getLogger(__name__).exception("Scheduled run raised.")
        msg = f"FAIL: scheduled run raised {brief_error(exc)}"
        print(msg)
        # run_scheduled did not get as far as recording the attempt; without
        # a record the hourly retry would not know this one failed.
        recorded = log_dir is not None and append_run_history(
            log_dir,
            {
                "kind": KIND_RETRY if retry else KIND_SCHEDULED,
                "attempt_id": attempt_id,
                "status": "failed",
                "message": msg,
                "retry_wanted": True,
            },
        )
        note = _retry_note(failures_now(), _retry_job_ready(), counted(recorded))
        print(note)
        if post:
            notify.post_to_slack(
                notify.alert_text(
                    f":warning: Betfair scheduled run failed\n{msg}\n{note}"
                ),
                creds,
            )
        return 1

    if retry and result.busy:
        # Another command holds the lock and is the attempt. Nothing was
        # recorded and nothing failed, so there is nothing to announce.
        print("Another downloader command is running; this retry stands down.")
        return 0
    if retry and result.superseded:
        # Another attempt delivered while this one waited to start, or the
        # attempt could not be counted; claim() has printed which.
        return 0

    note = (
        _retry_note(
            failures_now(), _retry_job_ready(), counted(result.history_recorded)
        )
        if result.retry_wanted
        else ""
    )
    delivered = not result.retry_wanted
    # A recovery is only announced once it is on record. If this success
    # could not be written, the history still ends in the earlier failure
    # (or this retry's claim) and the hourly job will run again; saying
    # "recovered" would be contradicted an hour later.
    recovered_from = (
        failures_before_latest(log_dir)
        if log_dir and delivered and result.history_recorded
        else 0
    )
    recovered = (
        f"Recovered after {recovered_from} failed attempt(s)." if recovered_from else ""
    )
    unrecorded = ""
    if delivered and not result.history_recorded and log_dir:
        pending = failures_in_a_row(log_dir)
        if pending:
            unrecorded = (
                "⚠️ This run delivered but could not be written to "
                "run_history.jsonl (see the log), so the history still shows "
                f"{pending} failure(s) in a row and a retry may run again."
            )

    if result.ok and result.status == "success":
        print(f"OK ({result.status}): {result.message}")
        for line in (note, recovered, unrecorded):
            if line:
                print(line)
        # A success can still carry a warning. It must reach Slack from
        # here: a low disk gave this pipeline both of its incidents, and a
        # warning that only lands in scheduler stdout is not a warning. A
        # run that asks for a retry is announced even if it carries none.
        if ("⚠️" in result.message or result.retry_wanted or unrecorded) and post:
            body = "\n".join(
                line for line in (result.message, note, recovered, unrecorded) if line
            )
            notify.post_to_slack(
                notify.alert_text(
                    f":warning: Betfair scheduled run succeeded with a warning\n{body}"
                ),
                creds,
            )
        elif recovered_from and post:
            notify.post_to_slack(
                notify.alert_text(
                    f":white_check_mark: Betfair scheduled run recovered after "
                    f"{recovered_from} failed attempt(s)\n{result.message}"
                ),
                creds,
            )
        return 0

    label = "PARTIAL" if result.ok else "FAIL"
    lines = [f"{label} ({result.status}): {result.message}"]
    lines.extend(f"  - {err}" for err in result.errors)
    if note:
        lines.append(note)
    for line in lines:
        print(line)

    if post:
        notify.post_to_slack(
            notify.alert_text(
                ":warning: Betfair scheduled run "
                + ("completed with problems" if result.ok else "failed")
                + "\n"
                + "\n".join(lines)
            ),
            creds,
        )

    # A partial run is not a success: exiting 0 hides an Azure publish failure
    # from launchd and from any monitoring built on the exit code.
    return 1


def cmd_retry(args: argparse.Namespace) -> int:
    """
    Run the scheduled pipeline again if the last attempt did not deliver.

    Behind the hourly ``com.betfair.results.retry`` job (``schedule
    install-retry``), which fires on the hours with no scheduled run. Most
    hours there is nothing to do and this exits at once without logging in
    to Betfair. It runs while the most recent attempts asked for a retry,
    and stops after six in a row (see ``scheduler.retry``).

    A configuration that cannot be loaded exits 2 without a Slack post: the
    scheduled run announces that, and an hourly repeat would bury it.

    Exit codes: 0=nothing to do or success, 1=failure, 2=bad configuration.
    """
    context.configure_logging()
    creds, schedule_cfg = context.load_creds_and_schedule(validate=True)

    from ..scheduler.retry import decide_retry
    from ..scheduler.runner import _resolve_log_dir

    decision = decide_retry(_resolve_log_dir(creds, schedule_cfg))
    print(decision.reason)
    if not decision.run:
        # Standing down is not a failure of this command; the reason is in
        # retry.out.log, and the scheduled run's own alert has already said
        # when the history could not be written.
        return 0
    return _run_and_announce(args, creds, schedule_cfg, retry=True)
