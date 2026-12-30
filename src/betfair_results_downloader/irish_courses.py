"""
Irish horse racing: which meetings are Irish, and how the feed says so.

The Betfair website names British and Irish meetings alike, with no country
in brackets ("Thurles 3rd Dec"), and the dashboard reads a racing track
without brackets as UK. The feed therefore gives an Irish meeting a country
tag the website does not, "Thurles (IRE) 3rd Dec", in the same position as
"(AUS)" or "(US)".

One rule decides, for every name in the feed whatever its source: a horse
racing track with no brackets whose name is on :data:`IRISH_COURSES`. The
racecard does carry a country code, but only for races it captured; a rule
that used it would tag the captured races of a course missing from the
list and leave that course's other races British. The dashboard applies
the same list to its history, which has no code at all. The racecard's
code is used to audit the list instead (:func:`course_list_disagreements`),
so a course Betfair starts covering, or spells another way, is reported by
the next run rather than silently counted as UK.

The list is every racecourse in Ireland, not the ones an account bets on.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pandas as pd

from .config import EVENTTYPE_HORSES
from .venue_tracks import IRISH_TAG_CODE, event_track

IRISH_TAG = f"({IRISH_TAG_CODE})"
# The racecard's ISO country code for a meeting in Ireland.
IRISH_COUNTRY_CODE = "IE"

# The 26 racecourses racing under Irish rules, as the website names them.
# Down Royal and Downpatrick are in Northern Ireland and race under Irish
# rules. Thirteen of these names had appeared on the live racecard or in
# the website history by 6 Dec 2026, every one with the spelling here; the
# other thirteen are unconfirmed spellings, which the audit below checks
# the first time the racecard shows them. No name here was shared with a
# course in another country, or with a greyhound track, in that data.
IRISH_COURSES = frozenset(
    {
        "Ballinrobe",
        "Bellewstown",
        "Clonmel",
        "Cork",
        "Curragh",
        "Down Royal",
        "Downpatrick",
        "Dundalk",
        "Fairyhouse",
        "Galway",
        "Gowran Park",
        "Kilbeggan",
        "Killarney",
        "Laytown",
        "Leopardstown",
        "Limerick",
        "Listowel",
        "Naas",
        "Navan",
        "Punchestown",
        "Roscommon",
        "Sligo",
        "Thurles",
        "Tipperary",
        "Tramore",
        "Wexford",
    }
)

_HORSE_PREFIX = "Horse Racing / "
_EVENT_END = " : "


def tag_irish_market(name: Any) -> Any:
    """
    'Horse Racing / Thurles 3rd Dec : R1 2m Hrd' ->
    'Horse Racing / Thurles (IRE) 3rd Dec : R1 2m Hrd'.

    Any other name is returned as it came: another sport, a track that
    already has brackets (a country, "(Unknown)", a pool-bet event or an
    earlier tag, so tagging twice changes nothing), a course not on the
    list, or a value that is not a website-style name at all.
    """
    if not isinstance(name, str) or not name.startswith(_HORSE_PREFIX):
        return name
    event, separator, market = name[len(_HORSE_PREFIX) :].partition(_EVENT_END)
    if not separator:
        return name
    track = event_track(event)
    # The second test keeps the slice below honest for an event that does
    # not begin with its track (stray leading space in an older feed).
    if track not in IRISH_COURSES or not event.startswith(track):
        return name
    when = event[len(track) :]
    return f"{_HORSE_PREFIX}{track} {IRISH_TAG}{when}{separator}{market}"


def tag_irish_markets(names: pd.Series) -> pd.Series:
    """:func:`tag_irish_market` over a column of feed names."""
    return names.map(tag_irish_market)


@dataclass(frozen=True)
class CourseListDisagreements:
    """Where the racecard's country codes and :data:`IRISH_COURSES` differ."""

    # Horse racing courses the racecard codes as Irish that are missing
    # from the list (or spelt differently there).
    irish_not_tagged: tuple[str, ...] = ()
    # Irish meetings in a sport the rule does not cover (greyhounds), which
    # no change to the list can tag. "event type N / Track".
    irish_other_sport: tuple[str, ...] = ()
    # Listed courses the racecard codes as another country. "Track (code)".
    tagged_not_irish: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(
            self.irish_not_tagged or self.irish_other_sport or self.tagged_not_irish
        )

    def warning(self) -> str | None:
        """One line for the run's alert; ``None`` when the two agree."""
        if not self:
            return None
        parts = []
        if self.irish_not_tagged:
            parts.append(
                f"the racecard shows Irish horse racing the feed still counts as "
                f"UK ({', '.join(self.irish_not_tagged)})"
            )
        if self.tagged_not_irish:
            parts.append(
                f"the feed tags as Irish courses the racecard places elsewhere "
                f"({', '.join(self.tagged_not_irish)})"
            )
        sentences = []
        if parts:
            sentences.append(
                f"{' and '.join(parts)}; IRISH_COURSES in irish_courses.py needs "
                f"correcting."
            )
        if self.irish_other_sport:
            sentences.append(
                f"Irish meetings outside horse racing count as UK "
                f"({', '.join(self.irish_other_sport)}); the Irish tag covers "
                f"horse racing only."
            )
        return f"⚠️ Results feed: {' '.join(sentences)}"


def _event_type(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def course_list_disagreements(
    racecard: pd.DataFrame | None,
) -> CourseListDisagreements:
    """
    Compare every racecard row that has a country code with the list.

    A bracketed event ("Dundalk (F/C)", a pool-bet variant of the plain
    meeting) is skipped: the feed never tags it, and the plain event beside
    it speaks for the course. A row captured before the racecard stored
    country codes has none and proves nothing either way.
    """
    if racecard is None or racecard.empty or "countryCode" not in racecard.columns:
        return CourseListDisagreements()
    not_tagged: set[str] = set()
    other_sport: set[str] = set()
    not_irish: set[str] = set()
    for event_type_id, event_name, raw_code in zip(
        racecard["eventTypeId"],
        racecard["eventName"],
        racecard["countryCode"],
        strict=True,
    ):
        code = str(raw_code or "").strip().upper()
        track = event_track(event_name)
        if not code or not track or "(" in track:
            continue
        horses = _event_type(event_type_id) == EVENTTYPE_HORSES
        listed = horses and track in IRISH_COURSES
        if code == IRISH_COUNTRY_CODE and not horses:
            other_sport.add(f"event type {event_type_id} / {track}")
        elif code == IRISH_COUNTRY_CODE and not listed:
            not_tagged.add(track)
        elif code != IRISH_COUNTRY_CODE and listed:
            not_irish.add(f"{track} ({code})")
    return CourseListDisagreements(
        irish_not_tagged=tuple(sorted(not_tagged)),
        irish_other_sport=tuple(sorted(other_sport)),
        tagged_not_irish=tuple(sorted(not_irish)),
    )
