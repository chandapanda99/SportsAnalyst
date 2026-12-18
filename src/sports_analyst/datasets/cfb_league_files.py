"""College football's league tier: national SportsDataverse season files covering every FBS and FCS game.

The ESPN packages (schedules, team_stats, player_stats, ...) are fetched one game at a time for selected schools. These
national files are a few megabytes a season, always cover the whole league, and give division and conference ranks
without downloading any other school. Files follow the college basketball connector's layout and loader contract.
"""
from __future__ import annotations

from datetime import UTC, date, datetime

import polars as pl

from sports_analyst.config import Settings
from sports_analyst.datasets.college_basketball import CollegeBasketballConnector, CollegeDatasetDefinition, CollegeLeague
from sports_analyst.datasets.snapshots import SnapshotReader

FOOTBALL = CollegeLeague("cfb", "College football", "espn_cfb", 2004)
LEAGUE_DATASETS = {
    "league_schedules": CollegeDatasetDefinition(
        "load_cfb_schedule", 2004, "cfb_schedules",
        "Every FBS and FCS game: date, week, score, division and conference (SportsDataverse schedule release)."),
    "league_team_boxscores": CollegeDatasetDefinition(
        "load_cfb_team_box", 2004, "espn_cfb_team_box", "ESPN team box scores for every game."),
    "league_player_boxscores": CollegeDatasetDefinition(
        "load_cfb_player_box", 2004, "espn_cfb_player_box", "ESPN player box scores for every game."),
    "league_conferences": CollegeDatasetDefinition(
        "load_cfb_team_group_seasons", 2004, "cfb_groups", "Each school's division and conference for the season."),
}
IDENTIFIERS = ("game_id", "team_id", "home_id", "away_id", "athlete_id", "conference_id", "subdivision_id", "division_id")


def latest_season(today: date | None = None) -> int:
    """College football seasons are named by their start year and kick off in late August."""
    today = today or datetime.now(UTC).date()
    return today.year if today.month >= 8 else today.year - 1


class CFBLeagueFiles(CollegeBasketballConnector):
    """Whole-league college football files, stored under the CFB connector's data directory."""

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__(settings, FOOTBALL)
        self.data_dir = self.data_dir / "league"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._reader = SnapshotReader(self.settings, self.data_dir)
        self.datasets = LEAGUE_DATASETS

    def dataset_available_seasons(self) -> dict[str, tuple[int, ...]]:
        last = latest_season()
        return {name: tuple(range(definition.minimum, last + 1)) for name, definition in self.datasets.items()}

    @staticmethod
    def normalize(frame: pl.DataFrame, season: int, dataset: str) -> pl.DataFrame:
        if dataset == "league_conferences" and "league" in frame.columns:
            frame = frame.filter(pl.col("league") == "cfb")
        return frame.with_columns(pl.lit(season).cast(pl.Int32).alias("season"),
                                  *[pl.col(column).cast(pl.String) for column in IDENTIFIERS if column in frame.columns])
