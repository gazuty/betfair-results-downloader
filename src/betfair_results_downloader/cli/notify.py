"""
Slack delivery for alerts and reports, and a credentials load that
announces its own failure.
"""

from __future__ import annotations

import argparse
import contextlib

# Under another name because load_creds_for_report has a parameter called
# `context`.
from . import context as cli_context

# Slack accepts far more, but an alert is read on a phone. Errors are already
# shortened where they are raised (error_text.brief_error); this is the
# backstop for anything that slips through.
_ALERT_MAX_CHARS = 3000


def alert_text(text: str) -> str:
    if len(text) <= _ALERT_MAX_CHARS:
        return text
    return text[:_ALERT_MAX_CHARS].rstrip() + " … (truncated; full text in the log)"


def post_to_slack(text: str, creds: dict | None = None) -> int:
    """
    Post ``text`` to Slack. Returns 0 on success, 1 on failure (reason printed).

    Credentials come from ~/.betfair/slack.json when present, so this still
    works when credentials.json itself is what could not be read.

    Callers that already hold parsed credentials should pass them: re-reading
    a cloud-backed credentials.json can fail after a long run (OneDrive may
    evict it mid-report), which would otherwise lose an embedded slack
    section and silence a report that had actually succeeded.
    """
    import io

    from ..secrets import credentials_path, load_credentials

    # Deliberately not load_creds_and_schedule: that also parses the schedule
    # section, so one malformed schedule value would discard a perfectly good
    # embedded slack section and leave the failure unreportable.
    if creds is not None:
        return _send_slack(text, creds)

    creds = {}
    try:
        # Silenced: the reason has already been reported by the caller.
        with contextlib.redirect_stdout(io.StringIO()):
            creds_file = credentials_path()
            if creds_file.exists():
                creds = load_credentials(creds_file) or {}
    except (SystemExit, Exception):
        # credentials.json may be the very thing that is broken; the local
        # ~/.betfair/slack.json still lets us report it.
        creds = {}
    return _send_slack(text, creds)


def _send_slack(text: str, creds: dict) -> int:
    """
    Post ``text`` with ``creds``, reporting any failure on stdout.

    Every message this CLI posts is built from plain text plus Slack
    ``*bold*`` and ``:emoji:``; none uses ``<link>`` syntax, so the whole
    text is escaped here, once, for whatever exception detail it carries.
    """
    from ..slack_notify import SlackNotConfigured, escape_mrkdwn, post_message

    try:
        post_message(escape_mrkdwn(text), creds)
    except SlackNotConfigured as exc:
        print(f"FAIL: Slack not configured: {exc}")
        return 1
    except Exception as exc:
        print(f"FAIL: Slack post failed: {type(exc).__name__}: {exc}")
        return 1
    print("Posted to Slack.")
    return 0


def load_creds_for_report(
    args: argparse.Namespace,
    *,
    validate: bool = False,
    context: str = "DM report",
):
    """
    Load credentials, announcing setup failures to Slack before they exit.

    ``validate`` is passed through to load_creds_and_schedule: the scheduled
    run needs the full fail-fast validation, so that a bad timezone or an
    oversized chunk setting exits 2 with collected errors rather than raising
    from deep inside the pipeline, outside every notification handler.

    ``context`` names the failing command in the alert. A run that never
    started must not report itself as a broken report.

    ``load_creds_and_schedule`` prints the reason and raises SystemExit, so
    without this wrapper the very failure the local Slack config exists to
    report -- an unreadable credentials.json -- would exit before any post is
    attempted. stdout is captured so the reason can be forwarded to Slack as
    well as printed for the launchd log.
    """
    import io

    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            creds, schedule_cfg = cli_context.load_creds_and_schedule(validate=validate)
    except SystemExit:
        detail = buf.getvalue().strip() or "FAIL: could not load credentials.json"
        print(detail)
        if getattr(args, "post_slack", False):
            post_to_slack(f":warning: Betfair {context} failed\n{detail}")
        raise
    except Exception as exc:
        # A backstop: load_creds_and_schedule turns the configuration
        # problems it knows into exit 2 itself. Anything else it raises is
        # reported the same way, never as a traceback from a scheduled job.
        printed = buf.getvalue().strip()
        if printed:
            print(printed)
        detail = f"FAIL: could not load configuration: {type(exc).__name__}: {exc}"
        print(detail)
        if getattr(args, "post_slack", False):
            post_to_slack(f":warning: Betfair {context} failed\n{detail}")
        raise SystemExit(2) from exc
    captured = buf.getvalue()
    if captured:
        print(captured, end="")
    return creds, schedule_cfg
