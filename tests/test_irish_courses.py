"""Irish meetings: the tag the feed adds, and the audit of the course list."""

from __future__ import annotations

import pandas as pd
import pytest

from betfair_results_downloader.irish_courses import (
    IRISH_COURSES,
    course_list_disagreements,
    tag_irish_market,
    tag_irish_markets,
)
from betfair_results_downloader.racecard import RACECARD_COLUMNS


@pytest.mark.parametrize(
    ("name", "tagged"),
    [
        (
            "Horse Racing / Thurles 3rd Dec : R1 2m Hrd",
            "Horse Racing / Thurles (IRE) 3rd Dec : R1 2m Hrd",
        ),
        # A course name of two words, and a market that has a colon of its own.
        (
            "Horse Racing / Gowran Park 21st Jun : 1m Hcp : Each Way",
            "Horse Racing / Gowran Park (IRE) 21st Jun : 1m Hcp : Each Way",
        ),
        # A name with no event date still has a track.
        ("Horse Racing / Naas : Win", "Horse Racing / Naas (IRE) : Win"),
    ],
)
def test_an_irish_meeting_gets_the_tag_before_its_date(name: str, tagged: str) -> None:
    assert tag_irish_market(name) == tagged


@pytest.mark.parametrize(
    "name",
    [
        # British, and a British course whose name only starts like an Irish one.
        "Horse Racing / Kempton 3rd Dec : 1m Hcp",
        "Horse Racing / Corkscrew Hill 3rd Dec : 1m Hcp",
        # Brackets already: another country, a guess, a pool-bet event.
        "Horse Racing / Ascot (AUS) 3rd Dec : R1 1400m",
        "Horse Racing / Cork (Unknown) 3rd Dec : Win",
        "Horse Racing / Dundalk (F/C) 3rd Dec : Forecast",
        # The rule is for horse racing only.
        "Greyhound Racing / Limerick 3rd Dec : A1 525y",
        "Football / Cork v Galway : Match Odds",
        # Not a website-style name.
        "Horse Racing / Thurles 3rd Dec",
        "Horse Racing /  Thurles 3rd Dec : 2m Hrd",
        "Thurles",
        "",
    ],
)
def test_every_other_name_is_left_alone(name: str) -> None:
    assert tag_irish_market(name) == name


def test_tagging_twice_changes_nothing_and_missing_values_pass_through() -> None:
    names = pd.Series(["Horse Racing / Cork 1st Oct : Win", None, float("nan")])

    once = tag_irish_markets(names)
    twice = tag_irish_markets(once)

    assert once[0] == "Horse Racing / Cork (IRE) 1st Oct : Win"
    assert twice[0] == once[0]
    assert pd.isna(once[1]) and pd.isna(once[2])


def test_the_list_is_the_twenty_six_irish_racecourses() -> None:
    assert len(IRISH_COURSES) == 26
    assert all(name == name.strip() and "(" not in name for name in IRISH_COURSES)


def _racecard(rows: list[tuple]) -> pd.DataFrame:
    """(eventTypeId, eventName, countryCode)."""
    return pd.DataFrame(
        [
            dict.fromkeys(RACECARD_COLUMNS, "")
            | {"eventTypeId": et, "eventName": event, "countryCode": code}
            for et, event, code in rows
        ],
        columns=RACECARD_COLUMNS,
    )


def test_a_racecard_that_agrees_with_the_list_raises_nothing() -> None:
    racecard = _racecard(
        [
            ("7", "Thurles 3rd Dec", "IE"),
            ("7", "Kempton 3rd Dec", "GB"),
            ("7", "Ascot (AUS) 3rd Dec", "AU"),
            # A pool-bet variant of an Irish meeting is never tagged, by design.
            ("7", "Dundalk (F/C) 3rd Dec", "IE"),
            # Captured before the racecard stored codes: proves nothing.
            ("7", "Navan 3rd Dec", ""),
            ("7", "Wincanton 3rd Dec", ""),
            ("4339", "Romford 3rd Dec", "GB"),
        ]
    )

    found = course_list_disagreements(racecard)

    assert not found
    assert found.warning() is None


def test_an_irish_meeting_the_rule_misses_is_reported_once() -> None:
    racecard = _racecard(
        [
            ("7", "Newcourse 3rd Dec", "IE"),
            ("7", "Newcourse 4th Dec", "ie"),
            ("4339", "Shelbourne Park 3rd Dec", "IE"),
        ]
    )

    found = course_list_disagreements(racecard)

    assert found.irish_not_tagged == ("Newcourse",)
    assert found.irish_other_sport == ("event type 4339 / Shelbourne Park",)
    assert found.tagged_not_irish == ()
    assert found.warning() == (
        "⚠️ Results feed: the racecard shows Irish horse racing the feed still "
        "counts as UK (Newcourse); IRISH_COURSES in irish_courses.py needs "
        "correcting."
    )
    assert found.note() == (
        "Results feed: Irish meetings outside horse racing count as UK (event type "
        "4339 / Shelbourne Park); the Irish tag covers horse racing only."
    )


def test_an_irish_greyhound_meeting_alone_is_noted_not_warned() -> None:
    found = course_list_disagreements(_racecard([("4339", "Limerick 3rd Dec", "IE")]))

    # Nothing can be corrected, so it is a log line, not a warning that
    # would repeat on every run while the racecard holds the meeting.
    assert found.warning() is None
    assert found.note() == (
        "Results feed: Irish meetings outside horse racing count as UK (event "
        "type 4339 / Limerick); the Irish tag covers horse racing only."
    )


def test_a_listed_course_the_racecard_places_elsewhere_is_reported() -> None:
    found = course_list_disagreements(_racecard([("7", "Down Royal 3rd Dec", "GB")]))

    assert found.tagged_not_irish == ("Down Royal (GB)",)
    assert found.warning().startswith("⚠️ Results feed: the feed tags as Irish")
    assert "IRISH_COURSES" in found.warning()


@pytest.mark.parametrize(
    "racecard",
    [None, pd.DataFrame(), pd.DataFrame({"eventTypeId": ["7"], "eventName": ["Cork"]})],
)
def test_no_racecard_or_one_without_codes_is_no_disagreement(racecard) -> None:
    assert not course_list_disagreements(racecard)
