"""Rules and team identity shared by the basketball leagues (NBA, NCAA men's, and later NCAA women's).

The NBA analysis engine (plugins/nba*.py) reads the game structure and the way team spellings resolve to one
canonical team from the *active league*. NBA stays the default; a college plugin activates its own league for
the duration of one analysis with ``using_league``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class BasketballRules:
    """Game structure that changes how plays and box scores are read. Sources are cited per league below."""

    league: str
    regulation_periods: int
    period_minutes: int
    overtime_minutes: int
    period_name: str  # "quarter" or "half"
    period_prefix: str  # "Q" or "H"
    shot_clock_seconds: int
    # Shot clock after an offensive rebound off the rim, when the rules reset it short of a full clock.
    offensive_rebound_reset_seconds: int | None
    # Team fouls: the foul number that first awards free throws on a non-shooting foul, and when the count resets.
    bonus_team_foul: int
    double_bonus_team_foul: int | None
    one_and_one: bool
    team_fouls_reset: str  # "quarter" or "half"
    foul_out: int
    # Player rates per this many minutes (36 in the NBA, 40 in college: one regulation game's worth for a starter).
    rate_minutes: int
    clutch_seconds: int = 300
    clutch_margin: int = 5

    @property
    def regulation_minutes(self) -> int:
        return self.regulation_periods * self.period_minutes

    def period_label(self, period: int | None) -> str | None:
        if period is None or period < 1:
            return None
        if period > self.regulation_periods:
            extra = period - self.regulation_periods
            return "OT" if extra == 1 else f"{extra}OT"
        return f"{self.period_prefix}{period}"

    def is_final_period(self, period: int | None) -> bool:
        """The last regulation period or any overtime: where clutch time can happen."""
        return period is not None and period >= self.regulation_periods

    def clutch_description(self) -> str:
        last = "fourth quarter" if self.period_name == "quarter" and self.regulation_periods == 4 else (
            "second half" if self.period_name == "half" else f"final {self.period_name}")
        return (f"Last {self.clutch_seconds // 60} minutes of the {last} or overtime with the score within "
                f"{self.clutch_margin} points")


# NBA rule book: four 12-minute quarters, 5-minute overtimes, 24-second clock (14 after an offensive rebound),
# two shots from the fifth team foul in a quarter, six personal fouls to foul out.
NBA_RULES = BasketballRules(
    league="nba", regulation_periods=4, period_minutes=12, overtime_minutes=5, period_name="quarter", period_prefix="Q",
    shot_clock_seconds=24, offensive_rebound_reset_seconds=14, bonus_team_foul=5, double_bonus_team_foul=None,
    one_and_one=False, team_fouls_reset="quarter", foul_out=6, rate_minutes=36,
)

# NCAA men's rules (2025-26 and 2026-27 books): two 20-minute halves, 5-minute overtimes, 30-second clock reset to
# 20 after an offensive rebound, one-and-one from the seventh team foul in a half, two shots from the tenth, five
# personal fouls to foul out. The committee discussed quarters in May 2026 without adopting them.
MBB_RULES = BasketballRules(
    league="mbb", regulation_periods=2, period_minutes=20, overtime_minutes=5, period_name="half", period_prefix="H",
    shot_clock_seconds=30, offensive_rebound_reset_seconds=20, bonus_team_foul=7, double_bonus_team_foul=10,
    one_and_one=True, team_fouls_reset="half", foul_out=5, rate_minutes=40,
)

# NCAA women's rules since 2015-16: four 10-minute quarters, 5-minute overtimes, 30-second clock (reset to 20 after an
# offensive rebound since 2019-20), two shots from the fifth team foul in a quarter with no one-and-one; team fouls
# reset each quarter and overtime carries the fourth quarter's count; five personal fouls foul a player out. Earlier
# seasons played men's-style halves, so the women's tab starts with 2016.
WBB_RULES = BasketballRules(
    league="wbb", regulation_periods=4, period_minutes=10, overtime_minutes=5, period_name="quarter", period_prefix="Q",
    shot_clock_seconds=30, offensive_rebound_reset_seconds=20, bonus_team_foul=5, double_bonus_team_foul=None,
    one_and_one=False, team_fouls_reset="quarter", foul_out=5, rate_minutes=40,
)


@dataclass(frozen=True)
class BasketballLeague:
    """One league as the shared engine sees it: its rules, names, and how recorded team values resolve."""

    rules: BasketballRules
    label: str  # "NBA", "college basketball"
    short_label: str  # used in titles: "NBA", "NCAA"
    canonical_team: Callable[[Any], str | None]
    # Named season segments: [{"value", "label", "description"}] and the game ids a segment selects.
    segments: list[dict[str, str]] = field(default_factory=list)
    segment_ids: Callable[[Any, int, str], set[str]] | None = None
    league_scope: str = ""  # who a league rank is computed among, e.g. "30 NBA franchises"
    team_label: Callable[[str], str] | None = None

    @property
    def sport_id(self) -> str:
        return self.rules.league


def _nba_league() -> BasketballLeague:
    from sports_analyst.plugins.nba import canonical_nba_team

    return BasketballLeague(rules=NBA_RULES, label="NBA", short_label="NBA", canonical_team=canonical_nba_team,
                            league_scope="30 NBA franchises; exhibition teams excluded")


_ACTIVE: ContextVar[BasketballLeague | None] = ContextVar("active_basketball_league", default=None)
_DEFAULT: list[BasketballLeague] = []


def active_league() -> BasketballLeague:
    league = _ACTIVE.get()
    if league is not None:
        return league
    if not _DEFAULT:
        _DEFAULT.append(_nba_league())
    return _DEFAULT[0]


def active_rules() -> BasketballRules:
    return active_league().rules


@contextmanager
def using_league(league: BasketballLeague) -> Iterator[BasketballLeague]:
    token = _ACTIVE.set(league)
    try:
        yield league
    finally:
        _ACTIVE.reset(token)


# Sports served by the shared basketball engine; seasons are labelled by their END year ("2025-26" is 2026).
COLLEGE_BASKETBALL_SPORTS = frozenset({"mbb", "wbb"})
BASKETBALL_SPORTS = frozenset({"nba"}) | COLLEGE_BASKETBALL_SPORTS
SPORT_LABELS = {"nfl": "NFL", "nba": "NBA", "cfb": "College Football", "mbb": "Men's College Basketball",
                "wbb": "Women's College Basketball", "soccer": "Soccer"}
