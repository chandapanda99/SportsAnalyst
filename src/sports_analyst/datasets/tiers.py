"""One download standard for every sport: a small league tier and a large detail tier.

League tier: schedules, standings, conferences, and team and player box scores. They are a few megabytes a season and
always cover the whole league, so league and conference ranks work in every analysis.

Detail tier: play-by-play, lineups, participation, match details and shots. How it downloads depends on its source:
- ``season_file``: one whole-league file per season that nearly every analysis reads (NFL and NBA play-by-play). It is
  downloaded whole; a team choice would not make the download any smaller.
- ``on_demand``: whole-league season files that are large and read only by some analyses (college basketball
  play-by-play, about 100 MB a season). They download when an analysis needs them.
- ``per_team``: the source serves one game at a time (college football and soccer match details), so detail downloads
  only for the selected teams, or for the analysis subject when it runs.

Every analysis downloads what it is missing when it runs; pre-fetching is optional in every sport.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

DetailStrategy = Literal["season_file", "on_demand", "per_team"]


@dataclass(frozen=True)
class DataTiers:
    """A sport declares whichever tier is the short list; every other package belongs to the other tier."""

    strategy: DetailStrategy
    league: frozenset[str] | None = None
    detail: frozenset[str] | None = None

    def is_league(self, dataset: str) -> bool:
        return dataset in self.league if self.league is not None else dataset not in (self.detail or frozenset())

    def split(self, datasets) -> tuple[list[str], list[str]]:
        """(league, detail) in the given order."""
        names = list(dict.fromkeys(datasets or []))
        return [name for name in names if self.is_league(name)], [name for name in names if not self.is_league(name)]

    @property
    def scoped(self) -> bool:
        return self.strategy == "per_team"


_COLLEGE_BASKETBALL = DataTiers("on_demand", detail=frozenset({"play_by_play", "shots", "lineups", "possessions"}))

TIERS: dict[str, DataTiers] = {
    "nfl": DataTiers("season_file", detail=frozenset({"play_by_play", "participation", "ftn_charting"})),
    "nba": DataTiers("season_file", detail=frozenset({"play_by_play", "shots", "lineups", "stats_play_by_play", "stats_shots"})),
    "mbb": _COLLEGE_BASKETBALL,
    "wbb": _COLLEGE_BASKETBALL,
    # Fixtures and results for every club come from the competition scoreboard; match details are one request each.
    "soccer": DataTiers("per_team", league=frozenset({"play_by_play"})),
    # National SportsDataverse files; the ESPN game-by-game packages (schedules, team_stats, ...) are per school.
    "cfb": DataTiers("per_team", league=frozenset({"league_schedules", "league_team_boxscores", "league_player_boxscores",
                                                   "league_conferences"})),
}


def tiers(sport: str) -> DataTiers:
    try:
        return TIERS[sport]
    except KeyError as error:
        raise ValueError(f"unsupported sport {sport!r}") from error
