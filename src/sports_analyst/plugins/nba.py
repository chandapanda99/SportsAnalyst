"""SportsDataverse-backed NBA analysis plugin."""

from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

import polars as pl

from sports_analyst.analysis.evidence import EvidenceCandidate, select_diverse_evidence
from sports_analyst.analysis.ordering import unique_records
from sports_analyst.datasets.nba import NBA_ALL_DATASETS, NBA_DATASETS, nba_live_transport_available, season_label_verified
from sports_analyst.models import (
    AggregateEvidence,
    AnalysisOptions,
    AnalysisPlan,
    AnalysisRequest,
    ChartArtifact,
    ComparisonWindowOption,
    DatasetManifest,
    MetricDefinition,
    MetricOption,
    PlannedToolCall,
    PlayerOption,
    PlayEvidence,
    PlayVisualization,
    SplitDimensionOption,
    TeamOption,
    ToolDefinition,
    ToolExecutionRecord,
    stable_id,
)
from sports_analyst.plugins.basketball import active_league, active_rules
from sports_analyst.plugins.nba_context import (
    ADMIN_EVENTS,
    GAME_SPLITS,
    PLAY_SPLITS,
    ROLLING_GAMES,
    attach_game_splits,
    canonical_column,
    change_point,
    filter_team,
    franchise_rows,
    identifier,
    rolling_mean,
    shot_attempts,
    shot_mix_accounting,
    situational_splits,
    stats_shot_attempts,
    trend_pattern,
    with_opponents,
    zone_profile,
)
from sports_analyst.plugins.nba_lineups import reconstruct_lineups
from sports_analyst.plugins.nba_possessions import OUTCOME_METRICS, possession_outcomes
from sports_analyst.plugins.nba_segments import (
    DATE_SEGMENT_PREFIX,
    NBA_SEGMENTS,
    available_segments,
    date_segment,
    segment_game_ids,
)
from sports_analyst.presentation.charts import metric_row_comparison_spec, season_range_comparison_spec

NBA_TEAMS = {
    "ATL": "Atlanta Hawks",
    "BOS": "Boston Celtics",
    "BKN": "Brooklyn Nets",
    "CHA": "Charlotte Hornets",
    "CHI": "Chicago Bulls",
    "CLE": "Cleveland Cavaliers",
    "DAL": "Dallas Mavericks",
    "DEN": "Denver Nuggets",
    "DET": "Detroit Pistons",
    "GS": "Golden State Warriors",
    "GSW": "Golden State Warriors",
    "HOU": "Houston Rockets",
    "IND": "Indiana Pacers",
    "LAC": "LA Clippers",
    "LAL": "Los Angeles Lakers",
    "MEM": "Memphis Grizzlies",
    "MIA": "Miami Heat",
    "MIL": "Milwaukee Bucks",
    "MIN": "Minnesota Timberwolves",
    "NO": "New Orleans Pelicans",
    "NOP": "New Orleans Pelicans",
    "NY": "New York Knicks",
    "NYK": "New York Knicks",
    "OKC": "Oklahoma City Thunder",
    "ORL": "Orlando Magic",
    "PHI": "Philadelphia 76ers",
    "PHX": "Phoenix Suns",
    "POR": "Portland Trail Blazers",
    "SA": "San Antonio Spurs",
    "SAC": "Sacramento Kings",
    "SAS": "San Antonio Spurs",
    "TOR": "Toronto Raptors",
    "UTAH": "Utah Jazz",
    "UTA": "Utah Jazz",
    "WSH": "Washington Wizards",
}
TEAM_ALIASES = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA"}
NBA_TEAM_CODES = frozenset(code for code in NBA_TEAMS if code not in TEAM_ALIASES)
NBA_TEAM_NAMES = {name.upper(): code for code, name in NBA_TEAMS.items() if code in NBA_TEAM_CODES}
SHOT_DISTANCE_PATTERN = re.compile(r"(?P<distance>\d+(?:\.\d+)?)\s*[- ]\s*(?:foot|feet)\b", re.IGNORECASE)


def _recorded_boolean(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "t", "yes", "y", "1"}:
            return True
        if normalized in {"false", "f", "no", "n", "0", ""}:
            return False
    return bool(value)


def _shot_result(description: str, scoring_play: Any, shooting_play: Any) -> str | None:
    text = description.casefold()
    if re.search(r"\b(?:makes|made)\b", text):
        return "Made"
    if re.search(r"\b(?:misses|missed)\b", text):
        return "Missed"
    if _recorded_boolean(shooting_play) and _recorded_boolean(scoring_play):
        return "Made"
    return None


def _shot_distance(description: str, row: dict[str, Any], point: tuple[float, float] | None) -> float | None:
    recorded = row.get("shot_distance")
    if recorded is not None:
        return float(recorded)
    match = SHOT_DISTANCE_PATTERN.search(description)
    if match:
        return float(match.group("distance"))
    if point:
        # NBA hoop center is 5.25 feet from the baseline on a 50-foot-wide court.
        return round(math.hypot(point[0] - 25.0, point[1] - 5.25), 1)
    return None


def _shot_value(description: str, row: dict[str, Any]) -> int | None:
    attempted = row.get("points_attempted")
    if attempted not in (None, 0, "0"):
        return int(attempted)
    text = description.casefold()
    if "three point" in text or "three-point" in text or "3-pt" in text or "3 point" in text:
        return 3
    score = row.get("score_value")
    return int(score) if score not in (None, 0, "0") else None


def _maybe_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _maybe_float_expr(frame: pl.DataFrame, column: str) -> pl.Expr:
    """``_maybe_float`` for a whole column; text such as "+5" is parsed once per distinct value."""
    if frame.schema[column].is_numeric():
        number = pl.col(column).cast(pl.Float64)
        return pl.when(number.is_finite()).then(number)
    values = frame.get_column(column).unique().to_list()
    return pl.col(column).replace_strict(values, [_maybe_float(value) for value in values], return_dtype=pl.Float64)


def _maybe_int(value: Any) -> int | None:
    """A recorded score; a missing value stays missing rather than becoming zero."""
    number = _maybe_float(value)
    return int(number) if number is not None else None


def _related_player_role(description: str, name: str | None) -> str | None:
    """Classify how a secondary athlete participated, using only the recorded text."""
    if not name:
        return None
    text, token = description.casefold(), name.casefold()
    index = text.find(token)
    window = text[index + len(token): index + len(token) + 32] if index >= 0 else text
    for role, keyword in (("assist", "assist"), ("steal", "steal"), ("block", "block"), ("foul drawn", "draws the foul")):
        if keyword in window:
            return role
    return None


def _player_directory(
        supplemental: dict[str, dict[int, pl.DataFrame]], season: int
) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """Map recorded player ids to display names and positions; no identities are inferred."""
    directory: dict[str, tuple[str, str]] = {}
    packages: list[str] = []
    crosswalk = supplemental.get("player_crosswalk", {}).get(season, pl.DataFrame())
    if not crosswalk.is_empty():
        wanted = [name for name in ("player_name", "espn_full_name", "nba_player_name", "nba_position", "espn_position",
                                    "nba_player_id", "espn_athlete_id") if name in crosswalk.columns]
        for row in crosswalk.select(wanted).unique(maintain_order=True).iter_rows(named=True):
            name = str(row.get("player_name") or row.get("espn_full_name") or row.get("nba_player_name") or "").strip()
            position = str(row.get("nba_position") or row.get("espn_position") or "").strip()
            if not name:
                continue
            for key in ("nba_player_id", "espn_athlete_id"):
                identifier = str(row.get(key) or "").strip()
                if identifier:
                    directory.setdefault(identifier, (name, position))
        if directory:
            packages.append("player_crosswalk")
    stats_rosters = supplemental.get("stats_game_rosters", {}).get(season, pl.DataFrame())
    if not stats_rosters.is_empty():
        before = len(directory)
        wanted = [name for name in ("player_id", "first_name", "last_name") if name in stats_rosters.columns]
        for row in stats_rosters.select(wanted).unique(maintain_order=True).iter_rows(named=True):
            identifier = str(row.get("player_id") or "").strip()
            name = " ".join(
                part for part in (str(row.get("first_name") or "").strip(), str(row.get("last_name") or "").strip()) if part
            )
            if identifier and name:
                directory.setdefault(identifier, (name, ""))
        if len(directory) > before:
            packages.append("stats_game_rosters")
    rosters = supplemental.get("game_rosters", {}).get(season, pl.DataFrame())
    if not rosters.is_empty():
        before = len(directory)
        wanted = [name for name in ("athlete_id", "player_id", "athlete_display_name", "player_name", "athlete_position")
                  if name in rosters.columns]
        for row in rosters.select(wanted).unique(maintain_order=True).iter_rows(named=True):
            identifier = str(row.get("athlete_id") or row.get("player_id") or "").strip()
            name = str(row.get("athlete_display_name") or row.get("player_name") or "").strip()
            position = str(row.get("athlete_position") or "").strip()
            if identifier and name and identifier not in directory:
                directory[identifier] = (name, position)
        if len(directory) > before:
            packages.append("game_rosters")
    return directory, packages


def _shot_point(row: dict[str, Any]) -> tuple[float, float] | None:
    """Normalize source coordinates to half-court feet with the near basket at y=5.25."""
    raw_x, raw_y = row.get("coordinate_x_raw"), row.get("coordinate_y_raw")
    if raw_x is not None and raw_y is not None:
        x, y = float(raw_x), float(raw_y)
        if 0 <= x <= 50 and 0 <= y <= 47:
            return x, y
        if 0 <= x <= 50 and 47 < y <= 94:
            return 50 - x, 94 - y
    x, y = row.get("coordinate_x"), row.get("coordinate_y")
    if x is None or y is None:
        return None
    x, y = float(x), float(y)
    return (x, y) if 0 <= x <= 50 and 0 <= y <= 47 else None


ESPN_TEAM_IDS = {
    "1": "ATL",
    "2": "BOS",
    "3": "NOP",
    "4": "CHI",
    "5": "CLE",
    "6": "DAL",
    "7": "DEN",
    "8": "DET",
    "9": "GSW",
    "10": "HOU",
    "11": "IND",
    "12": "LAC",
    "13": "LAL",
    "14": "MIA",
    "15": "MIL",
    "16": "MIN",
    "17": "BKN",
    "18": "NYK",
    "19": "ORL",
    "20": "PHI",
    "21": "PHX",
    "22": "POR",
    "23": "SAC",
    "24": "SAS",
    "25": "OKC",
    "26": "UTA",
    "27": "WSH",
    "28": "TOR",
    "29": "MEM",
    "30": "CHA",
}
NBA_STATS_TEAM_IDS = {
    str(1610612737 + index): code
    for index, code in enumerate(
        (
            "ATL",
            "BOS",
            "CLE",
            "NOP",
            "CHI",
            "DAL",
            "DEN",
            "GSW",
            "HOU",
            "LAC",
            "LAL",
            "MIA",
            "MIL",
            "MIN",
            "BKN",
            "NYK",
            "ORL",
            "IND",
            "PHI",
            "PHX",
            "POR",
            "SAC",
            "SAS",
            "OKC",
            "TOR",
            "UTA",
            "MEM",
            "WSH",
            "DET",
            "CHA",
        )
    )
}


def canonical_nba_team(value: Any) -> str | None:
    token = str(value or "").strip().upper()
    if token.endswith(".0") and token[:-2].isdigit():
        token = token[:-2]
    token = TEAM_ALIASES.get(token, token)
    if token in NBA_TEAM_CODES:
        return token
    return NBA_TEAM_NAMES.get(token) or ESPN_TEAM_IDS.get(token) or NBA_STATS_TEAM_IDS.get(token)


# metric -> label, category, domain, subjects, description, higher-is-better
METRICS: dict[str, tuple[str, str, str, list[str], str, bool | None]] = {
    "points_per_game": ("Points per game", "Scoring", "offense", ["team", "player"], "Average points scored per game.", True),
    "offensive_rating": ("Offensive rating", "Efficiency", "offense", ["team"], "Points scored per 100 possessions, so fast and slow teams can be compared fairly.", True),
    "defensive_rating": ("Defensive rating", "Efficiency", "defense", ["team"], "Points allowed per 100 possessions, so fast and slow teams can be compared fairly.", False),
    "net_rating": ("Net rating", "Efficiency", "defense", ["team"], "Offensive rating minus defensive rating.", True),
    "opponent_points_per_game": ("Opponent points per game", "Scoring allowed", "defense", ["team"],
                                 "Average points allowed per game.", False),
    "opponent_effective_fg_pct": ("Opponent effective field-goal percentage", "Shooting allowed", "defense", ["team"],
                                  "Opponents' field-goal percentage adjusted for the value of threes.", False),
    "forced_turnover_rate": ("Forced turnover rate", "Defensive possessions", "defense", ["team"],
                             "Opponent turnovers, including team turnovers, per estimated possession.", True),
    "opponent_free_throw_rate": ("Opponent free-throw rate", "Fouling", "defense", ["team"],
                                 "Opponent free-throw attempts per opponent field-goal attempt.", False),
    "pace": ("Estimated pace", "Tempo", "offense", ["team"], "Estimated possessions per game.", None),
    "win_pct": ("Win percentage", "Results", "offense", ["team"], "Share of games won.", True),
    "field_goal_pct": ("Field-goal percentage", "Shooting", "shooting", ["team", "player"], "Made field goals divided by attempts.", True),
    "three_point_pct": ("Three-point percentage", "Shooting", "shooting", ["team", "player"], "Made threes divided by attempts.", True),
    "effective_fg_pct": (
        "Effective field-goal percentage",
        "Shooting",
        "shooting",
        ["team", "player"],
        "Field-goal percentage adjusted for the value of threes.",
        True,
    ),
    "true_shooting_pct": (
        "True-shooting percentage",
        "Shooting",
        "shooting",
        ["team", "player"],
        "Scoring efficiency including field goals and free throws.",
        True,
    ),
    "three_point_rate": (
        "Three-point attempt rate",
        "Shot profile",
        "shooting",
        ["team", "player"],
        "Share of field-goal attempts taken from three.",
        None,
    ),
    "free_throw_rate": ("Free-throw rate", "Shot profile", "shooting", ["team", "player"],
                        "Free-throw attempts per field-goal attempt.", True),
    "assists_per_game": ("Assists per game", "Playmaking", "playmaking", ["team", "player"], "Average assists per game.", True),
    "assist_turnover_ratio": (
        "Assist-to-turnover ratio",
        "Playmaking",
        "playmaking",
        ["team", "player"],
        "Assists divided by turnovers.",
        True,
    ),
    "rebounds_per_game": ("Rebounds per game", "Rebounding", "rebounding", ["team", "player"], "Average total rebounds per game.", True),
    "offensive_rebounds_per_game": (
        "Offensive rebounds per game",
        "Rebounding",
        "rebounding",
        ["team", "player"],
        "Average offensive rebounds per game.",
        True,
    ),
    "offensive_rebound_pct": ("Offensive rebound percentage", "Rebounding", "rebounding", ["team"],
                              "Share of available offensive rebounds collected: ORB / (ORB + opponent DRB).", True),
    "defensive_rebound_pct": ("Defensive rebound percentage", "Rebounding", "rebounding", ["team"],
                              "Share of available defensive rebounds collected: DRB / (DRB + opponent ORB).", True),
    "turnovers_per_game": ("Turnovers per game", "Ball security", "turnovers", ["team", "player"], "Average turnovers per game.", False),
    "turnover_rate": ("Turnover rate", "Ball security", "turnovers", ["team"], "Turnovers per estimated possession.", False),
    "minutes_per_game": ("Minutes per game", "Usage", "usage", ["player"], "Average minutes played.", None),
    "usage_proxy": ("Usage proxy", "Usage", "usage", ["player"], "Shooting attempts, free throws, and turnovers per minute.", None),
    "usage_rate": ("Usage rate", "Usage", "usage", ["player"],
                   "Share of team possessions the player used (FGA + 0.44 × FTA + TOV) while on court.", None),
    "points_per_100": ("Points per 100 possessions", "Scoring", "scoring", ["player"],
                       "Points per 100 team possessions while the player was on court (minutes-share estimate).", True),
    "assists_per_100": ("Assists per 100 possessions", "Playmaking", "playmaking", ["player"],
                        "Assists per 100 team possessions while the player was on court (minutes-share estimate).", True),
    "rebounds_per_100": ("Rebounds per 100 possessions", "Rebounding", "rebounding", ["player"],
                         "Rebounds per 100 team possessions while the player was on court (minutes-share estimate).", True),
    "plus_minus_per_game": ("Plus/minus per game", "Impact", "impact", ["player"], "The team's points minus the opponent's while the player was on the floor, per game.", True),
    "steals_per_36": ("Steals per 36 minutes", "Defensive events", "defense", ["player"],
                      "Recorded steals per 36 minutes played.", True),
    "blocks_per_36": ("Blocks per 36 minutes", "Defensive events", "defense", ["player"],
                      "Recorded blocks per 36 minutes played.", True),
    "defensive_rebounds_per_36": ("Defensive rebounds per 36 minutes", "Defensive events", "defense", ["player"],
                                  "Recorded defensive rebounds per 36 minutes played.", True),
    "fouls_per_36": ("Personal fouls per 36 minutes", "Defensive discipline", "defense", ["player"],
                     "Recorded personal fouls per 36 minutes played.", False),
    "steals_per_40": ("Steals per 40 minutes", "Defensive events", "defense", ["player"],
                      "Recorded steals per 40 minutes played.", True),
    "blocks_per_40": ("Blocks per 40 minutes", "Defensive events", "defense", ["player"],
                      "Recorded blocks per 40 minutes played.", True),
    "defensive_rebounds_per_40": ("Defensive rebounds per 40 minutes", "Defensive events", "defense", ["player"],
                                  "Recorded defensive rebounds per 40 minutes played.", True),
    "fouls_per_40": ("Personal fouls per 40 minutes", "Defensive discipline", "defense", ["player"],
                     "Recorded personal fouls per 40 minutes played.", False),
    "steals_per_100": ("Steals per 100 possessions", "Defensive events", "defense", ["player"],
                       "Steals per 100 team possessions while the player was on court (minutes-share estimate).", True),
    "blocks_per_100": ("Blocks per 100 possessions", "Defensive events", "defense", ["player"],
                       "Blocks per 100 team possessions while the player was on court (minutes-share estimate).", True),
    "defensive_rebounds_per_100": ("Defensive rebounds per 100 possessions", "Defensive events", "defense", ["player"],
                                   "Defensive rebounds per 100 team possessions while on court (minutes-share estimate).", True),
    "fouls_per_100": ("Personal fouls per 100 possessions", "Defensive discipline", "defense", ["player"],
                      "Personal fouls per 100 team possessions while on court (minutes-share estimate).", False),
    "on_court_defensive_rating": ("On-court defensive rating", "On-court defense", "defense", ["player"],
                                  "Points allowed per 100 possessions by the five-player units the player was part of.", False),
    "published_points_per_game": ("Published points per game", "Published season", "published", ["team", "player"],
                                  "ESPN's published season scoring average.", True),
    "published_rebounds_per_game": ("Published rebounds per game", "Published season", "published", ["team", "player"],
                                    "ESPN's published season rebounding average.", True),
    "published_assists_per_game": ("Published assists per game", "Published season", "published", ["team", "player"],
                                   "ESPN's published season assist average.", True),
    "published_steals_per_game": ("Published steals per game", "Published season", "published", ["team", "player"],
                                  "ESPN's published season steal average.", True),
    "published_blocks_per_game": ("Published blocks per game", "Published season", "published", ["team", "player"],
                                  "ESPN's published season block average.", True),
    "published_field_goal_pct": ("Published field-goal percentage", "Published season", "published", ["team", "player"],
                                 "ESPN's published season field-goal percentage.", True),
    "published_three_point_pct": ("Published three-point percentage", "Published season", "published", ["team", "player"],
                                  "ESPN's published season three-point percentage.", True),
    "published_minutes_per_game": ("Published minutes per game", "Published season", "published", ["player"],
                                   "ESPN's published season minutes average.", None),
    "published_games_played": ("Published games played", "Published season", "published", ["team", "player"],
                               "Games played in ESPN's published season statistics.", None),
    "lineup_net_rating": (
        "Lineup net rating",
        "Lineups",
        "lineups",
        ["team", "player"],
        "Points scored minus points allowed per 100 possessions by five-player lineups, weighted by minutes.",
        True,
    ),
    "lineup_off_rating": (
        "Lineup offensive rating",
        "Lineups",
        "lineups",
        ["team", "player"],
        "Points scored per 100 possessions by five-player lineups, weighted by minutes.",
        True,
    ),
    "lineup_def_rating": (
        "Lineup defensive rating",
        "Lineups",
        "lineups",
        ["team", "player"],
        "Points allowed per 100 possessions by five-player lineups, weighted by minutes.",
        False,
    ),
}

# Game states only the college play-by-play records: bonus free-throw trips and foul trouble. The college plugin
# attaches each count to box-score rows; a metric is Σ numerator / Σ denominator, or Σ numerator per game when the
# denominator is None, over the games whose play-by-play recorded it.
GAME_STATE_METRICS: dict[str, tuple[str, str | None]] = {
    "bonus_trips_per_game": ("bonus_trips", None),
    "one_and_one_trips_per_game": ("one_and_one_trips", None),
    "double_bonus_trips_per_game": ("double_bonus_trips", None),
    "one_and_one_front_end_pct": ("one_and_one_front_end_made", "one_and_one_trips"),
    "bonus_free_throw_points_per_game": ("bonus_free_throw_points", None),
    "opponent_bonus_trips_per_game": ("opp_bonus_trips", None),
    "opponent_one_and_one_front_end_pct": ("opp_one_and_one_front_end_made", "opp_one_and_one_trips"),
    "foul_trouble_game_pct": ("foul_trouble_games", None),
    "foul_trouble_minutes_per_game": ("foul_trouble_minutes_sat", None),
}
METRICS.update({
    "bonus_trips_per_game": ("Bonus free-throw trips per game", "Fouls and bonus", "fouls", ["team"],
                             "Free-throw trips earned because the opponent was in the bonus.", True),
    "one_and_one_trips_per_game": ("1-and-1 trips per game", "Fouls and bonus", "fouls", ["team"],
                                   "Bonus trips with the opponent at 7 to 9 team fouls in the half.", None),
    "double_bonus_trips_per_game": ("Double-bonus trips per game", "Fouls and bonus", "fouls", ["team"],
                                    "Bonus trips with the opponent at 10 or more team fouls in the half.", True),
    "one_and_one_front_end_pct": ("1-and-1 front-end make rate", "Fouls and bonus", "fouls", ["team"],
                                  "Share of 1-and-1 trips whose first free throw went in.", True),
    "bonus_free_throw_points_per_game": ("Bonus free-throw points per game", "Fouls and bonus", "fouls", ["team"],
                                         "Points scored on bonus free throws.", True),
    "opponent_bonus_trips_per_game": ("Opponent bonus trips per game", "Fouls and bonus", "fouls", ["team"],
                                      "Bonus free-throw trips the team's fouling gave the opponent.", False),
    "opponent_one_and_one_front_end_pct": ("Opponent 1-and-1 front-end make rate", "Fouls and bonus", "fouls", ["team"],
                                           "Share of opponent 1-and-1 trips whose first free throw went in.", False),
    "foul_trouble_game_pct": ("Foul-trouble game rate", "Foul trouble", "fouls", ["player"],
                              "Share of games with 2 fouls in the first half or 4 fouls later.", False),
    "foul_trouble_minutes_per_game": ("Minutes sat in foul trouble per game", "Foul trouble", "fouls", ["player"],
                                      "Game minutes on the bench after reaching foul trouble, until returning or the half ended.",
                                      False),
})

# A player domain is offered for a season only when the player's box scores record the activity it measures.
PLAYER_DOMAIN_ACTIVITY = {
    "scoring": ("points", "field_goals_attempted"),
    "shooting": ("field_goals_attempted",),
    "playmaking": ("assists",),
    "rebounding": ("rebounds",),
    "defense": ("steals", "blocks"),
    "turnovers": ("minutes",),
    "usage": ("minutes",),
    "lineups": ("minutes",),
    "impact": ("plus_minus",),
}

DEFAULTS = {
    "offense": ["points_per_game", "offensive_rating", "effective_fg_pct", "turnover_rate"],
    "defense": ["defensive_rating", "opponent_effective_fg_pct", "forced_turnover_rate", "win_pct",
                "steals_per_36", "blocks_per_36", "defensive_rebounds_per_36", "fouls_per_36", "on_court_defensive_rating"],
    "published": ["published_points_per_game", "published_rebounds_per_game", "published_assists_per_game",
                  "published_field_goal_pct"],
    "shooting": ["effective_fg_pct", "true_shooting_pct", "three_point_rate"],
    "playmaking": ["assists_per_game", "assist_turnover_ratio"],
    "rebounding": ["rebounds_per_game", "offensive_rebounds_per_game"],
    "turnovers": ["turnovers_per_game", "turnover_rate"],
    "lineups": ["lineup_net_rating", "lineup_off_rating", "lineup_def_rating"],
    "scoring": ["points_per_game", "true_shooting_pct"],
    "usage": ["minutes_per_game", "usage_rate"],
    "impact": ["plus_minus_per_game", "lineup_net_rating"],
}

DOMAINS = [
    {"value": "offense", "label": "Offense", "description": "Team scoring, efficiency, and pace.", "subject_type": "team"},
    {"value": "defense", "label": "Defense", "subject_type": "both",
     "description": "Team: opponent scoring and defensive efficiency. Player: steals, blocks, defensive boards, fouls and on-court rating."},
    {"value": "scoring", "label": "Scoring", "description": "Player scoring volume and efficiency.", "subject_type": "player"},
    {"value": "shooting", "label": "Shooting", "description": "Shot efficiency and three-point mix.", "subject_type": "both"},
    {"value": "playmaking", "label": "Playmaking", "description": "Assists and ball distribution.", "subject_type": "both"},
    {"value": "rebounding", "label": "Rebounding", "description": "Total and offensive rebounding.", "subject_type": "both"},
    {"value": "turnovers", "label": "Turnovers", "description": "Turnover volume and possession security.", "subject_type": "both"},
    {"value": "usage", "label": "Usage", "description": "Player minutes and offensive involvement.", "subject_type": "player"},
    {"value": "impact", "label": "Impact", "description": "Box plus/minus and lineup context.", "subject_type": "player"},
    {"value": "lineups", "label": "Lineups", "description": "Five-player-unit performance.", "subject_type": "both"},
    {"value": "published", "label": "Published season", "subject_type": "both",
     "description": "ESPN's published season statistics, for full-season comparisons only."},
]
SPLIT_DIMENSIONS = {
    "home_away": ("Home / away", "Compare venue context."),
    "opponent": ("Opponent", "Compare performance by opponent (three or more games against them in each window)."),
    "rest": ("Rest", "Compare back-to-backs, one day of rest, and two or more days of rest."),
    "period": ("Period", "Compare field-goal efficiency by quarter or overtime."),
    "score_state": ("Score state", "Compare field-goal efficiency while leading, tied, or trailing before the shot."),
    "clutch": ("Clutch time", "Last five minutes of the fourth quarter or overtime with the score within five points."),
}
# Shot-based splits need play-by-play only; game splits need box scores. Both stay cheap.
DEFAULT_SPLITS = ["home_away", "rest"]
DEFAULT_SPLITS_BY_DOMAIN = {"shooting": ["home_away", "rest", "score_state"], "scoring": ["home_away", "rest", "score_state"],
                            "defense": ["home_away", "rest", "score_state"]}
PER_100 = {"points_per_100": "points", "assists_per_100": "assists", "rebounds_per_100": "rebounds",
           "steals_per_100": "steals", "blocks_per_100": "blocks", "defensive_rebounds_per_100": "defensive_rebounds",
           "fouls_per_100": "fouls"}
PER_36 = {"steals_per_36": "steals", "blocks_per_36": "blocks", "defensive_rebounds_per_36": "defensive_rebounds",
          "fouls_per_36": "fouls"}
# College rates use 40 minutes, one regulation game (MBB_RULES.rate_minutes); the NBA uses 36.
PER_40 = {name.replace("_per_36", "_per_40"): column for name, column in PER_36.items()}
# ESPN publishes season statistics in long format: one (category, stat_name, value) row per statistic.
PUBLISHED_STATS = {
    "published_points_per_game": {"player": ("averages", "avgPoints"), "team": ("offensive", "avgPoints")},
    "published_rebounds_per_game": {"player": ("averages", "avgRebounds"), "team": ("general", "avgRebounds")},
    "published_assists_per_game": {"player": ("averages", "avgAssists"), "team": ("offensive", "avgAssists")},
    "published_steals_per_game": {"player": ("averages", "avgSteals"), "team": ("defensive", "avgSteals")},
    "published_blocks_per_game": {"player": ("averages", "avgBlocks"), "team": ("defensive", "avgBlocks")},
    "published_field_goal_pct": {"player": ("averages", "fieldGoalPct"), "team": ("offensive", "fieldGoalPct")},
    "published_three_point_pct": {"player": ("averages", "threePointFieldGoalPct"), "team": ("offensive", "threePointFieldGoalPct")},
    "published_minutes_per_game": {"player": ("averages", "avgMinutes")},
    "published_games_played": {"player": ("averages", "gamesPlayed"), "team": ("general", "gamesPlayed")},
}
OPPONENT_METRICS = {"opponent_effective_fg_pct", "forced_turnover_rate", "opponent_free_throw_rate",
                    "offensive_rebound_pct", "defensive_rebound_pct"}


@dataclass
class NBAAnalysisResult:
    aggregate_evidence: list[AggregateEvidence]
    play_evidence: list[PlayEvidence]
    charts: list[ChartArtifact]
    executions: list[ToolExecutionRecord]
    caveats: list[str]


def _team(value: Any) -> str | None:
    """The active league's canonical team (an NBA franchise code by default)."""
    return active_league().canonical_team(value)


def _lg() -> str:
    """The active league's name for messages and titles ("NBA" unless a college analysis is running)."""
    return active_league().label


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _numeric(frame: pl.DataFrame, column: str) -> pl.Expr:
    return pl.col(column).cast(pl.Float64, strict=False) if column in frame.columns else pl.lit(None, dtype=pl.Float64)


def _ratio(frame: pl.DataFrame, numerator: str, denominator: str) -> float | None:
    if numerator not in frame.columns or denominator not in frame.columns:
        return None
    values = frame.select(_numeric(frame, numerator).sum().alias("n"), _numeric(frame, denominator).sum().alias("d")).row(0)
    return float(values[0] / values[1]) if values[1] else None


def _mean(frame: pl.DataFrame, column: str) -> float | None:
    if column not in frame.columns:
        return None
    value = frame.select(_numeric(frame, column).mean()).item()
    return float(value) if value is not None else None


def _sum(frame: pl.DataFrame, column: str) -> float | None:
    if column not in frame.columns:
        return None
    value = frame.select(_numeric(frame, column).sum()).item()
    return float(value) if value is not None else None


def _with_team_context(rows: pl.DataFrame, supplemental: dict[str, dict[int, pl.DataFrame]], season: int) -> pl.DataFrame:
    """Attach the player's team same-game totals (``tm_*``): minutes from every teammate's row, and box-score
    attempts, turnovers and possessions from the team row with its opponent. Missing context stays null."""
    if rows.is_empty() or "game_id" not in rows.columns or "team_abbreviation" not in rows.columns:
        return rows
    rows = canonical_column(rows.with_columns(pl.col("game_id").cast(pl.String)), "team_abbreviation", "_team")
    players = supplemental.get("player_boxscores", {}).get(season, pl.DataFrame())
    if {"game_id", "team_abbreviation", "minutes"} <= set(players.columns):
        minutes = (canonical_column(players.with_columns(pl.col("game_id").cast(pl.String)), "team_abbreviation", "_team")
                   .group_by(["game_id", "_team"]).agg(_numeric(players, "minutes").sum().alias("tm_minutes")))
        rows = rows.join(minutes, on=["game_id", "_team"], how="left")
    teams = with_opponents(franchise_rows(supplemental.get("team_boxscores", {}).get(season, pl.DataFrame())))
    turnovers = _turnover_column(teams)
    possessions = _possession_expr(teams)
    if turnovers and possessions is not None and {"game_id", "team_abbreviation"} <= set(teams.columns):
        opponent = _possession_expr(teams, "opp_")
        estimate = possessions if opponent is None else pl.when(opponent.is_not_null()).then(0.5 * (possessions + opponent)).otherwise(
            possessions)
        context = canonical_column(teams.with_columns(pl.col("game_id").cast(pl.String)), "team_abbreviation", "_team").select(
            "game_id", "_team", _numeric(teams, "field_goals_attempted").alias("tm_field_goals_attempted"),
            _numeric(teams, "free_throws_attempted").alias("tm_free_throws_attempted"), _numeric(teams, turnovers).alias("tm_turnovers"),
            estimate.alias("tm_possessions")).unique(["game_id", "_team"], keep="first")
        rows = rows.join(context, on=["game_id", "_team"], how="left")
    return rows.drop("_team")


def _turnover_column(frame: pl.DataFrame, prefix: str = "") -> str | None:
    """Team rows record player turnovers and team turnovers separately; possessions need both."""
    return next((f"{prefix}{name}" for name in ("total_turnovers", "turnovers", "team_turnovers") if f"{prefix}{name}" in frame.columns),
                None)


def _possession_expr(frame: pl.DataFrame, prefix: str = "") -> pl.Expr | None:
    turnovers = _turnover_column(frame, prefix)
    names = [f"{prefix}field_goals_attempted", f"{prefix}offensive_rebounds", f"{prefix}free_throws_attempted"]
    if turnovers is None or not set(names) <= set(frame.columns):
        return None
    return (_numeric(frame, names[0]) - _numeric(frame, names[1]) + _numeric(frame, turnovers) + 0.44 * _numeric(frame, names[2]))


def _possessions(frame: pl.DataFrame) -> float | None:
    """Box-score possession estimate, averaged with the opponent's estimate wherever its row is recorded."""
    own = _possession_expr(frame)
    if own is None:
        return None
    opponent = _possession_expr(frame, "opp_")
    estimate = own if opponent is None else pl.when(opponent.is_not_null()).then(0.5 * (own + opponent)).otherwise(own)
    value = frame.select(estimate.sum()).item()
    return float(value) if value is not None else None


def _complete(frame: pl.DataFrame, columns: Iterable[str]) -> pl.DataFrame | None:
    """Rows where every named field is recorded; missing opponent data is not zero."""
    columns = list(columns)
    if not set(columns) <= set(frame.columns):
        return None
    return frame.filter(pl.all_horizontal(_numeric(frame, column).is_not_null() for column in columns))


def _game_state_metric(frame: pl.DataFrame, name: str) -> float | None:
    numerator, denominator = GAME_STATE_METRICS[name]
    if numerator not in frame.columns or (denominator and denominator not in frame.columns):
        return None
    rows = frame.filter(pl.col(numerator).is_not_null() & (pl.col(denominator).is_not_null() if denominator else pl.lit(True)))
    if rows.is_empty():
        return None
    total = float(rows.get_column(numerator).cast(pl.Float64).sum())
    if denominator:
        base = float(rows.get_column(denominator).cast(pl.Float64).sum())
        return total / base if base else None
    games = rows.get_column("game_id").n_unique() if "game_id" in rows.columns else rows.height
    return total / games if games else None


def _metric(frame: pl.DataFrame, name: str, subject_type: str) -> float | None:
    if name in GAME_STATE_METRICS:
        return _game_state_metric(frame, name)
    games = frame.get_column("game_id").n_unique() if "game_id" in frame.columns else frame.height
    points_col = "team_score" if subject_type == "team" else "points"
    rebound_col = "total_rebounds" if subject_type == "team" else "rebounds"
    turnover_col = (_turnover_column(frame) if subject_type == "team" else "turnovers") or "turnovers"
    if name == "net_rating":
        offense, defense = _metric(frame, "offensive_rating", subject_type), _metric(frame, "defensive_rating", subject_type)
        return offense - defense if offense is not None and defense is not None else None
    if name == "opponent_points_per_game":
        allowed = _sum(frame, "opponent_team_score")
        return allowed / games if games and allowed is not None else None
    if name in OPPONENT_METRICS:
        opponent_turnovers = _turnover_column(frame, "opp_") or "opp_turnovers"
        fields = {
            "opponent_effective_fg_pct": ["opp_field_goals_made", "opp_three_point_field_goals_made", "opp_field_goals_attempted"],
            "forced_turnover_rate": [opponent_turnovers, "opp_field_goals_attempted", "opp_offensive_rebounds",
                                     "opp_free_throws_attempted"],
            "opponent_free_throw_rate": ["opp_free_throws_attempted", "opp_field_goals_attempted"],
            "offensive_rebound_pct": ["offensive_rebounds", "opp_defensive_rebounds"],
            "defensive_rebound_pct": ["defensive_rebounds", "opp_offensive_rebounds"],
        }[name]
        rows = _complete(frame, fields)
        if rows is None or rows.is_empty():
            return None
        if name == "opponent_effective_fg_pct":
            attempts = _sum(rows, fields[2]) or 0
            return ((_sum(rows, fields[0]) or 0) + 0.5 * (_sum(rows, fields[1]) or 0)) / attempts if attempts else None
        if name == "forced_turnover_rate":
            possessions = _possessions(rows)
            return (_sum(rows, fields[0]) or 0) / possessions if possessions else None
        if name == "opponent_free_throw_rate":
            return _ratio(rows, *fields)
        own, other = _sum(rows, fields[0]) or 0, _sum(rows, fields[1]) or 0
        return own / (own + other) if own + other else None
    if name == "usage_rate":
        fields = ["field_goals_attempted", "free_throws_attempted", "turnovers", "minutes", "tm_minutes",
                  "tm_field_goals_attempted", "tm_free_throws_attempted", "tm_turnovers"]
        rows = _complete(frame, fields)
        if rows is None or rows.is_empty():
            return None
        total = {field: _sum(rows, field) or 0 for field in fields}
        player = total["field_goals_attempted"] + 0.44 * total["free_throws_attempted"] + total["turnovers"]
        team = total["tm_field_goals_attempted"] + 0.44 * total["tm_free_throws_attempted"] + total["tm_turnovers"]
        return 100 * player * (total["tm_minutes"] / 5) / (total["minutes"] * team) if total["minutes"] and team else None
    if name in PER_36 or name in PER_40:
        column, per = (PER_36[name], 36) if name in PER_36 else (PER_40[name], 40)
        rows = _complete(frame, [column, "minutes"])
        if rows is None or rows.is_empty():
            return None
        minutes = _sum(rows, "minutes") or 0
        return per * (_sum(rows, column) or 0) / minutes if minutes else None
    if name in PER_100:
        rows = _complete(frame, [PER_100[name], "minutes", "tm_minutes", "tm_possessions"])
        if rows is None or rows.is_empty():
            return None
        share = _numeric(rows, "minutes") / (_numeric(rows, "tm_minutes") / 5)
        on_court = rows.select((_numeric(rows, "tm_possessions") * share).sum()).item()
        return 100 * (_sum(rows, PER_100[name]) or 0) / on_court if on_court else None
    if name == "free_throw_rate":
        return _ratio(frame, "free_throws_attempted", "field_goals_attempted")
    if name == "points_per_game":
        points = _sum(frame, points_col)
        return points / games if games and points is not None else None
    if name == "field_goal_pct":
        return _ratio(frame, "field_goals_made", "field_goals_attempted")
    if name == "three_point_pct":
        return _ratio(frame, "three_point_field_goals_made", "three_point_field_goals_attempted")
    if name == "effective_fg_pct":
        fga = _sum(frame, "field_goals_attempted") or 0
        if not fga:
            return None
        made = _sum(frame, "field_goals_made") or 0
        threes = _sum(frame, "three_point_field_goals_made") or 0
        return float((made + 0.5 * threes) / fga)
    if name == "true_shooting_pct":
        if not {points_col, "field_goals_attempted", "free_throws_attempted"} <= set(frame.columns):
            return None
        points = _sum(frame, points_col) or 0
        attempts = (_sum(frame, "field_goals_attempted") or 0) + 0.44 * (_sum(frame, "free_throws_attempted") or 0)
        return float(points / (2 * attempts)) if attempts else None
    if name == "three_point_rate":
        return _ratio(frame, "three_point_field_goals_attempted", "field_goals_attempted")
    if name == "assists_per_game":
        assists = _sum(frame, "assists")
        return assists / games if games and assists is not None else None
    if name == "assist_turnover_ratio":
        return _ratio(frame, "assists", turnover_col)
    if name == "rebounds_per_game":
        rebounds = _sum(frame, rebound_col)
        return rebounds / games if games and rebounds is not None else None
    if name == "offensive_rebounds_per_game":
        rebounds = _sum(frame, "offensive_rebounds")
        return rebounds / games if games and rebounds is not None else None
    if name == "turnovers_per_game":
        turnovers = _sum(frame, turnover_col)
        return turnovers / games if games and turnovers is not None else None
    if name in {"pace", "offensive_rating", "defensive_rating", "turnover_rate"}:
        possessions = _possessions(frame)
        if not possessions:
            return None
        if name == "pace":
            return possessions / games if games else None
        if name == "turnover_rate":
            turnovers = _sum(frame, turnover_col)
            return turnovers / possessions if turnovers is not None else None
        score = points_col if name == "offensive_rating" else "opponent_team_score"
        points = _sum(frame, score)
        return 100 * points / possessions if points is not None else None
    if name == "win_pct":
        return _mean(frame, "team_winner")
    if name == "minutes_per_game":
        return _mean(frame, "minutes")
    if name == "usage_proxy":
        required = {"field_goals_attempted", "free_throws_attempted", turnover_col, "minutes"}
        if not required <= set(frame.columns):
            return None
        minutes = _sum(frame, "minutes") or 0
        events = (
                (_sum(frame, "field_goals_attempted") or 0) + 0.44 * (_sum(frame, "free_throws_attempted") or 0) + (
                _sum(frame, turnover_col) or 0)
        )
        return float(events / minutes) if minutes else None
    if name == "plus_minus_per_game":
        return _mean(frame, "plus_minus")
    if name.startswith("lineup_"):
        source = {"lineup_net_rating": "net_rating", "lineup_off_rating": "off_rating", "lineup_def_rating": "def_rating"}[name]
        if source not in frame.columns:
            return None
        weight = "poss" if "poss" in frame.columns else "min" if "min" in frame.columns else None
        if weight:
            valid = frame.filter(_numeric(frame, source).is_not_null() & _numeric(frame, weight).is_not_null())
            values = valid.select(
                (_numeric(valid, source) * _numeric(valid, weight)).sum().alias("n"), _numeric(valid, weight).sum().alias("d")
            ).row(0)
            return float(values[0] / values[1]) if values[1] else None
        return _mean(frame, source)
    return None


def _window_segment(window: Any) -> str:
    """The window's named segment, or a date-window token when the window has custom dates."""
    if getattr(window, "start_date", None) or getattr(window, "end_date", None):
        return date_segment(window.start_date, window.end_date)
    return window.segment or "full_season"


def _segment_title(segment: str) -> str:
    if segment.startswith(DATE_SEGMENT_PREFIX):
        _, start, end, *_rest = segment.split(":")
        return f"{start or 'Season start'} to {end or 'season end'}"
    return segment.replace("_", " ").title()


def _effective_segment(segment: str, season_type: str) -> str:
    if segment.startswith(DATE_SEGMENT_PREFIX):
        phase = {"REG": "regular_season", "POST": "playoffs"}.get(season_type, "")
        return segment[:-1] + phase if segment.endswith(":") else segment
    if segment == "full_season":
        return {"REG": "regular_season", "POST": "playoffs"}.get(season_type, segment)
    return segment


def _metric_unit(metric: str) -> str:
    if metric in PER_36:
        return "per 36 minutes"
    if metric in PER_40:
        return "per 40 minutes"
    if metric in {"published_field_goal_pct", "published_three_point_pct"}:
        return "rate"
    if metric == "published_games_played":
        return "games"
    if metric.startswith("published_"):
        return "per game"
    if metric == "on_court_defensive_rating":
        return "per 100 possessions"
    if metric == "usage_rate":
        return "percent of team possessions"
    if metric.startswith("lineup_") or metric in PER_100 or metric in {"offensive_rating", "defensive_rating", "net_rating"}:
        return "per 100 possessions"
    if metric.endswith("pct") or "rate" in metric or metric in {"win_pct", "usage_proxy"}:
        return "rate"
    return "per game"


def _sample_size(frame: pl.DataFrame, metric: str) -> int:
    if metric.startswith("lineup_"):
        for column in ("poss", "min"):
            value = _sum(frame, column)
            if value is not None:
                return max(0, round(value))
        return frame.height
    return frame.get_column("game_id").n_unique() if "game_id" in frame.columns else frame.height


def _metric_game_values(frame: pl.DataFrame, metric: str, subject_type: str) -> list[float]:
    if metric.startswith("lineup_") or "game_id" not in frame.columns:
        return []
    values = []
    for game in frame.partition_by("game_id", maintain_order=True):
        value = _metric(game, metric, subject_type)
        if value is not None and math.isfinite(value):
            values.append(value)
    return values


def _metric_game_rows(frame: pl.DataFrame, metric: str, subject_type: str) -> list[dict[str, Any]]:
    if metric.startswith("lineup_") or "game_id" not in frame.columns:
        return []
    result = []
    for game in frame.partition_by("game_id", maintain_order=True):
        value = _metric(game, metric, subject_type)
        if value is None or not math.isfinite(value):
            continue
        row = game.row(0, named=True)
        raw_game_date = row.get("game_date") or row.get("date")
        game_date = raw_game_date.isoformat() if hasattr(raw_game_date, "isoformat") else raw_game_date
        result.append(
            {
                "game_id": str(row.get("game_id")),
                "opponent": row.get("opponent_team_abbreviation") or row.get("opponent_abbreviation"),
                "game_date": game_date,
                "value": value,
            }
        )
    # Charts enumerate these rows as consecutive games; provider file order is not chronology.
    return sorted(result, key=lambda row: (row["game_date"] is None, row["game_date"] or "", row["game_id"]))


def _difference_interval(baseline: list[float], comparison: list[float]) -> tuple[float | None, float | None]:
    if len(baseline) < 2 or len(comparison) < 2:
        return None, None
    delta = statistics.mean(comparison) - statistics.mean(baseline)
    standard_error = math.sqrt(statistics.variance(baseline) / len(baseline) + statistics.variance(comparison) / len(comparison))
    return delta - 1.96 * standard_error, delta + 1.96 * standard_error


PUBLISHED_PERCENTAGES = {"published_field_goal_pct", "published_three_point_pct"}
POSSESSION_DOMAINS = {"offense", "defense", "turnovers", "rebounding"}


def _published_rows(supplemental: dict[str, dict[int, pl.DataFrame]], season: int, subject: Any) -> pl.DataFrame:
    """The subject's rows from ESPN's published season statistics (long format: one row per statistic)."""
    if subject.type == "team":
        frame = supplemental.get("team_season_stats", {}).get(season, pl.DataFrame())
        if frame.is_empty():
            return frame
        columns = tuple(column for column in ("team_abbreviation", "team_slug", "team_id") if column in frame.columns)
        return filter_team(frame, subject.id, columns) if columns else frame.head(0)
    frame = supplemental.get("player_season_stats", {}).get(season, pl.DataFrame())
    column = next((name for name in ("athlete_id", "player_id") if name in frame.columns), None)
    if frame.is_empty() or column is None:
        return frame.head(0)
    return frame.filter(pl.col(column).cast(pl.String).map_elements(identifier, return_dtype=pl.String) == identifier(subject.id))


def _published_value(rows: pl.DataFrame, metric: str, subject_type: str) -> float | None:
    """A published statistic exactly as ESPN recorded it; a statistic ESPN did not record stays missing."""
    key = PUBLISHED_STATS.get(metric, {}).get(subject_type)
    if key is None or rows.is_empty() or not {"category", "stat_name", "value"} <= set(rows.columns):
        return None
    values = (rows.filter((pl.col("category").cast(pl.String) == key[0]) & (pl.col("stat_name").cast(pl.String) == key[1]))
              .get_column("value").cast(pl.Float64, strict=False).drop_nulls())
    if values.is_empty():
        return None
    value = float(values[0])
    # ESPN records percentages on a 0-100 scale; reports use rates.
    return value / 100 if metric in PUBLISHED_PERCENTAGES else value


def _published_games(rows: pl.DataFrame, subject_type: str) -> int:
    games = _published_value(rows, "published_games_played", subject_type)
    return int(games) if games is not None else 0


def _opponent_adjusted_ratings(subject_frame: pl.DataFrame, league: dict[str, pl.DataFrame],
                               opponent_col: str) -> dict[str, Any] | None:
    """Leave-one-game-out opponent adjustment of a team's offensive and defensive ratings.

    Each game's rating moves by how far the opponent's rating, measured without that game, sits from the
    league average; games are weighted by their estimated possessions.
    """
    if "game_id" not in subject_frame.columns or opponent_col not in subject_frame.columns:
        return None
    averages = {}
    for side in ("offensive_rating", "defensive_rating"):
        values = [value for frame in league.values() if (value := _metric(frame, side, "team")) is not None]
        if not values:
            return None
        averages[side] = statistics.mean(values)
    totals = {"possessions": 0.0, "offense": 0.0, "defense": 0.0, "raw_offense": 0.0, "raw_defense": 0.0}
    games = 0
    for row in subject_frame.partition_by("game_id", maintain_order=True):
        opponent = _team(row[0, opponent_col])
        game = str(row[0, "game_id"])
        possessions = _possessions(row)
        offense, defense = _metric(row, "offensive_rating", "team"), _metric(row, "defensive_rating", "team")
        if opponent not in league or not possessions or offense is None or defense is None:
            continue
        others = league[opponent].filter(pl.col("game_id").cast(pl.String) != game)
        opponent_defense = _metric(others, "defensive_rating", "team")
        opponent_offense = _metric(others, "offensive_rating", "team")
        if opponent_defense is None or opponent_offense is None:
            continue
        games += 1
        totals["possessions"] += possessions
        totals["raw_offense"] += possessions * offense
        totals["raw_defense"] += possessions * defense
        # A tougher defense (lower rating) than average raises the adjusted offense, and vice versa.
        totals["offense"] += possessions * (offense - (opponent_defense - averages["defensive_rating"]))
        totals["defense"] += possessions * (defense - (opponent_offense - averages["offensive_rating"]))
    if not games or not totals["possessions"]:
        return None
    weight = totals["possessions"]
    adjusted_offense, adjusted_defense = totals["offense"] / weight, totals["defense"] / weight
    return {"games": games, "possessions": round(weight, 1),
            "opponent_adjusted_offensive_rating": adjusted_offense,
            "opponent_adjusted_defensive_rating": adjusted_defense,
            "opponent_adjusted_net_rating": adjusted_offense - adjusted_defense,
            "raw_offensive_rating": totals["raw_offense"] / weight, "raw_defensive_rating": totals["raw_defense"] / weight}


class NBAPlugin:
    sport_id = "nba"
    display_name = "NBA"
    # NBA sources mix ESPN and NBA Stats ids for one person, so players merge by name; college names repeat across schools.
    players_keyed_by_id = False

    def required_play_by_play_columns(self, request: AnalysisRequest) -> set[str]:
        del request
        return {
            "season",
            "season_type",
            "game_id",
            "play_id",
            "description",
            "text",
            "period",
            "clock",
            "type_text",
            "type_abbreviation",
            "team_id",
            "team_abbreviation",
            "athlete_id_1",
            "athlete_id_2",
            "athlete_id_3",
            "athlete_name_1",
            "athlete_name_2",
            "athlete_name_3",
            "home_team_id",
            "away_team_id",
            "home_team_abbrev",
            "away_team_abbrev",
            "home_score",
            "away_score",
            "score_value",
            "scoring_play",
            "shooting_play",
            "points_attempted",
            "coordinate_x",
            "coordinate_y",
            "coordinate_x_raw",
            "coordinate_y_raw",
            "game_date",
            "home_team_name",
            "away_team_name",
            "start_quarter_seconds_remaining",
            "start_game_seconds_remaining",
        }

    def required_supplemental_datasets(self, request: AnalysisRequest) -> set[str]:
        selected = {
            "schedules",
            "lineups_v3",
            "possessions_v3",
            "game_rosters",
            "stats_game_rosters",
            "player_crosswalk",
            "team_boxscores",  # player usage and per-100 rates need the team's same-game row
            *(() if request.subject is None or request.subject.type == "team" else ("player_boxscores",)),
        }
        if request.analysis_domain == "shooting":
            # ESPN's shots package repeats play-by-play rows; NBA Stats shots add recorded distances.
            selected.update({"stats_shots", "stats_schedules"})
        if request.analysis_domain in {"lineups", "impact"}:
            # Box-score starters let lineups be rebuilt from play-by-play for any segment.
            selected.update({"lineups", "lineups_v3", "possessions_v3", "player_boxscores"})
        if request.subject and request.subject.type == "player":
            selected.update({"player_crosswalk", "player_core"})
            if request.analysis_domain == "defense":
                # On-court defensive rating reads five-player units, published or rebuilt from play-by-play.
                selected.update({"lineups", "lineups_v3", "possessions_v3", "player_boxscores"})
        if request.analysis_domain == "published" or any(metric in PUBLISHED_STATS for metric in request.metrics):
            selected.add("team_season_stats" if request.subject is None or request.subject.type == "team" else "player_season_stats")
        return selected

    def tools(self) -> list[ToolDefinition]:
        definitions = [
            ("get_analysis_options", "Return valid NBA subjects, datasets, metrics, segments, and splits."),
            ("validate_analysis_scope", "Validate NBA subjects, segments, fields, and sample requirements."),
            ("compare_time_windows", "Compare team or player metrics across NBA season segments, with game-level intervals; "
                                     "team possessions average both teams' estimates and player rates count appearances only."),
            ("analyze_season_trends", "Measure every NBA season in an inclusive range."),
            ("analyze_game_trends", "Game-by-game series with a 5-game rolling average, whether the change holds across "
                                    "blocks of games (sustained, mixed or outlier-concentrated), and a descriptive change point."),
            ("rank_game_outliers", "Rank games that most exceeded or trailed the segment expectation."),
            ("benchmark_against_league", "League rank, percentile and league average for up to four metrics in both windows "
                                         "(30 franchises; exhibition teams excluded)."),
            ("analyze_situational_split", "Compare venue, opponent and rest (back-to-backs) from box scores, and quarter, "
                                          "score state and clutch time from field-goal attempts, with minimum samples."),
            ("decompose_metric_change", "Split the change in points per field-goal attempt into shot mix and shot-making by "
                                        "zone; the parts reconcile exactly."),
            ("adjust_for_opponents", "Describe the strength of the opponents faced in each window versus the league average, and "
                                     "estimate opponent-adjusted team ratings with a leave-one-game-out adjustment."),
            ("compare_shot_profiles", "Zone shares and zone FG% on field-goal attempts (free throws excluded), using NBA Stats "
                                      "recorded distances when they cover every game."),
            ("compare_possession_outcomes", "Estimate possessions from the order of play-by-play events and compare the share "
                                            "ending in a score or turnover, transition and second-chance possessions."),
            ("compare_player_usage", "Compare player minutes, usage rate, offensive involvement, assists and turnovers."),
            ("analyze_lineup_performance", "Rank five-player units by possessions and net rating, from the NBA Stats aggregate or "
                                           "rebuilt from play-by-play substitutions for any segment."),
            ("find_representative_possessions", "Supporting and counterexample plays; team defense uses the opponent's possessions "
                                                "scored from the defense's side, and player evidence credits assists, steals and blocks."),
            ("explain_metric", "Return an NBA metric definition, formula, and limitations."),
            ("query_play_by_play", "Run constrained read-only SQL against registered NBA play-by-play views."),
        ]
        return [ToolDefinition(name=name, description=description) for name, description in definitions]

    def analysis_options(self, manifests: list[DatasetManifest], context: Any = None) -> AnalysisOptions:
        context = context if isinstance(context, dict) else {}
        pbp_manifests = [item for item in manifests if item.dataset == "play_by_play"]
        available = sorted({item.season for item in pbp_manifests})
        # Exhibition entries can appear in schedule and box-score releases. The
        # analysis subject list is intentionally limited to the 30 NBA franchises.
        teams = [TeamOption(value=code, label=NBA_TEAMS[code]) for code in sorted(NBA_TEAM_CODES)]
        availability: dict[str, list[str]] = {}
        schedules = context.get("schedules", {})
        for season, schedule in schedules.items():
            availability[str(season)] = [item["value"] for item in available_segments(schedule, int(season))]
        dataset_seasons = {dataset: sorted({item.season for item in manifests if item.dataset == dataset}) for dataset in NBA_ALL_DATASETS}
        metric_options = [
            MetricOption(
                value=value,
                label=metadata[0],
                category=metadata[1],
                description=metadata[4],
                analysis_domain=metadata[2],
                available_seasons=available,  # lineups can be rebuilt from play-by-play when the aggregate is absent
                subject_types=metadata[3],
            )
            for value, metadata in METRICS.items()
            if self._offers_metric(value)
        ]
        return AnalysisOptions(
            data_setup={
                "label": "Basketball essentials",
                "description": "Compare team efficiency and player production, then inspect the plays behind the numbers.",
                "required_datasets": ["play_by_play", "schedules", "team_boxscores", "player_boxscores"],
                "recommended_datasets": [],
                "descriptions": {"play_by_play": "Recorded events for play evidence.", "schedules": "Game dates and season phases.",
                                 "team_boxscores": "Team scoring and efficiency.", "player_boxscores": "Player scoring and contributions."},
            },
            sport=self.sport_id,
            teams=teams,
            available_seasons=available,
            syncable_seasons=sorted({season for definition in NBA_DATASETS.values() for season in definition.available_seasons},
                                    reverse=True),
            metrics=metric_options,
            default_metrics=DEFAULTS["offense"],
            analysis_domains=DOMAINS,
            default_metrics_by_domain=DEFAULTS,
            split_dimensions=[
                SplitDimensionOption(value=value, label=label, description=description, available_seasons=available)
                for value, (label, description) in SPLIT_DIMENSIONS.items()
            ],
            comparison_windows=[
                ComparisonWindowOption(
                    value="full_seasons", label="Season range", description="Every season from the first through the last, each shown in the trend."
                ),
                ComparisonWindowOption(
                    value="season_segments", label="Season segments", description="Compare parts of a season, such as the regular season and the playoffs."
                ),
                ComparisonWindowOption(
                    value="date_ranges", label="Date ranges",
                    description="Compare the games played between two sets of dates."
                ),
                ComparisonWindowOption(
                    value="head_to_head", label="Head-to-head", description="Compare two teams or two players over the same season or seasons."
                ),
                ComparisonWindowOption(
                    value="before_after_milestone", label="Before vs. after", description="Compare the games before and after a point in the season, such as the All-Star break."
                ),
            ],
            week_values=[],
            syncable_datasets=list(NBA_DATASETS),
            dataset_min_seasons={dataset: definition.minimum for dataset, definition in NBA_DATASETS.items()},
            dataset_available_seasons={dataset: list(definition.available_seasons) for dataset, definition in NBA_DATASETS.items()},
            subject_types=[{"value": "team", "label": "Team"}, {"value": "player", "label": "Player"}],
            season_segments=NBA_SEGMENTS,
            segment_availability=availability,
            optional_capabilities={
                "live_nba_stats": nba_live_transport_available(),
                "lineups": bool(dataset_seasons["lineups"]),
                "possession_evidence": bool(dataset_seasons["possessions_v3"]),
            },
        )

    @staticmethod
    def _offers_metric(metric: str) -> bool:
        """Per-40 rates and bonus/foul-trouble game states belong to the college leagues; the NBA offers per-36."""
        return metric not in PER_40 and metric not in GAME_STATE_METRICS

    def explain_metric(self, metric: str) -> MetricDefinition:
        normalized = metric.strip().lower()
        if normalized not in METRICS:
            raise ValueError(f"unsupported {_lg()} metric {metric!r}")
        label, category, _domain, _subjects, description, higher = METRICS[normalized]
        formulas = {
            "offensive_rating": "100 × points / estimated possessions",
            "defensive_rating": "100 × opponent points / estimated possessions",
            "effective_fg_pct": "(FGM + 0.5 × 3PM) / FGA",
            "true_shooting_pct": "points / (2 × (FGA + 0.44 × FTA))",
            "usage_proxy": "(FGA + 0.44 × FTA + TOV) / minutes",
            "usage_rate": "100 × (FGA + 0.44 × FTA + TOV) × (team minutes / 5) / (minutes × (team FGA + 0.44 × team FTA + team TOV))",
            "points_per_100": "100 × points / Σ(team possessions × minutes / (team minutes / 5))",
            "assists_per_100": "100 × assists / Σ(team possessions × minutes / (team minutes / 5))",
            "rebounds_per_100": "100 × rebounds / Σ(team possessions × minutes / (team minutes / 5))",
            "net_rating": "offensive rating − defensive rating",
            "opponent_points_per_game": "opponent points / games",
            "opponent_effective_fg_pct": "(opponent FGM + 0.5 × opponent 3PM) / opponent FGA",
            "forced_turnover_rate": "opponent TOV (including team turnovers) / estimated possessions",
            "opponent_free_throw_rate": "opponent FTA / opponent FGA",
            "free_throw_rate": "FTA / FGA",
            "offensive_rebound_pct": "ORB / (ORB + opponent DRB)",
            "defensive_rebound_pct": "DRB / (DRB + opponent ORB)",
            "pace": "estimated possessions / games",
            "turnover_rate": "TOV (including team turnovers for teams) / estimated possessions",
            **{name: f"36 × {column.replace('_', ' ')} / minutes" for name, column in PER_36.items()},
            **{name: f"40 × {column.replace('_', ' ')} / minutes" for name, column in PER_40.items()},
            **{name: f"100 × {column.replace('_', ' ')} / Σ(team possessions × minutes / (team minutes / 5))"
               for name, column in PER_100.items() if name not in {"points_per_100", "assists_per_100", "rebounds_per_100"}},
            "on_court_defensive_rating": "Σ(unit defensive rating × unit possessions) / Σ unit possessions, over units including the player",
            **{name: (f"Σ {numerator.replace('_', ' ')} / Σ {denominator.replace('_', ' ')}" if denominator
                      else f"Σ {numerator.replace('_', ' ')} / games with play-by-play")
               for name, (numerator, denominator) in GAME_STATE_METRICS.items()},
            **{name: f"total {label_part} / games" for name, label_part in {
                "points_per_game": "points", "assists_per_game": "assists", "rebounds_per_game": "rebounds",
                "offensive_rebounds_per_game": "offensive rebounds", "turnovers_per_game": "turnovers",
                "minutes_per_game": "minutes", "plus_minus_per_game": "plus/minus"}.items()},
            "win_pct": "wins / games",
            "field_goal_pct": "FGM / FGA",
            "three_point_pct": "3PM / 3PA",
            "three_point_rate": "3PA / FGA",
            "assist_turnover_ratio": "assists / turnovers",
            **{name: "Σ(unit rating × unit minutes) / Σ unit minutes"
               for name in ("lineup_net_rating", "lineup_off_rating", "lineup_def_rating")},
            **{name: f"ESPN published {stats.get('player', stats.get('team'))[1]}" for name, stats in PUBLISHED_STATS.items()},
        }
        limitations = ["Estimated possessions = FGA − ORB + TOV + 0.44 × FTA, averaged with the opponent's estimate when "
                       "the opponent's box-score row is recorded."] if "estimated possessions" in formulas.get(normalized, "") else []
        if normalized in OPPONENT_METRICS:
            limitations.append("Games without a recorded opponent box-score row are excluded from this metric, not counted as zero.")
        if normalized in PUBLISHED_STATS:
            limitations = ["ESPN's own season figure, compared only across full seasons; a statistic ESPN did not publish stays "
                           "missing.", "A player's published figures cover every team the player appeared for that season."]
        elif "player" in _subjects:
            limitations.append("Player per-game rates count only games the player appeared in; did-not-play rows are excluded.")
        return MetricDefinition(
            value=normalized,
            label=label,
            category=category,
            description=description,
            formula=formulas.get(normalized, description),
            qualifying_plays="Completed games in the periods you chose.",
            interpretation=("Higher is better." if higher else "Lower is better." if higher is False
                            else "Neither higher nor lower is better on its own; it describes style or role."),
            higher_is_better=higher,
            limitations=limitations,
        )

    def resolve_team(self, team: str) -> str:
        normalized = team.strip().upper()
        return TEAM_ALIASES.get(normalized, normalized)

    def resolve_players(self, query: str, sources: Iterable[tuple[int, pl.DataFrame]]) -> list[PlayerOption]:
        needle = query.strip().lower()
        found: dict[str, dict[str, Any]] = {}
        for season, frame in sources:
            id_candidates = ("athlete_id", "espn_athlete_id", "player_id", "nba_player_id", "nba_id", "person_id")
            id_col = next((name for name in id_candidates if name in frame.columns), None)
            name_col = next(
                (
                    name
                    for name in (
                    "display_name",
                    "athlete_display_name",
                    "espn_full_name",
                    "player_name",
                    "player",
                    "full_name",
                    "nba_player_name",
                    "name",
                )
                    if name in frame.columns
                ),
                None,
            )
            if not name_col and {"first_name", "last_name"} <= set(frame.columns):
                name_col = "__resolved_player_name"
                frame = frame.with_columns(pl.concat_str("first_name", "last_name", separator=" ").alias(name_col))
            if not id_col or not name_col:
                continue
            team_col = next((name for name in ("team_abbreviation", "team_name", "team_id") if name in frame.columns), None)
            position_col = next(
                (
                    name
                    for name in ("athlete_position_abbreviation", "athlete_position", "position_abbreviation", "position", "nba_position")
                    if name in frame.columns
                ),
                None,
            )
            activity_cols = sorted({column for names in PLAYER_DOMAIN_ACTIVITY.values() for column in names} & set(frame.columns))
            gated = "minutes" in activity_cols
            # Box scores hold one row per game: reduce each to its active domains so a player's games collapse to a few rows.
            activity = []
            for domain, fields in PLAYER_DOMAIN_ACTIVITY.items() if gated else ():
                recorded = [_maybe_float_expr(frame, field) for field in fields if field in activity_cols]
                if domain == "impact":
                    # Plus/minus can be zero or negative; it counts when recorded for a game the player played.
                    active = (_maybe_float_expr(frame, "minutes") > 0) & pl.any_horizontal(
                        [pl.lit(False), *(value.is_not_null() for value in recorded)])
                else:
                    active = pl.any_horizontal([pl.lit(False), *(value > 0 for value in recorded)])
                activity.append(active.fill_null(False).alias(f"__active_{domain}"))
            columns = [id_col, name_col, *([team_col] if team_col else []), *([position_col] if position_col else []), *activity]
            for row in frame.select(columns).drop_nulls([id_col, name_col]).unique(maintain_order=True).iter_rows(named=True):
                player_id, name = str(row[id_col]), str(row[name_col])
                team_code = _team(row.get(team_col)) if team_col else None
                if team_col and row.get(team_col) and not team_code:
                    continue
                if needle and needle not in name.lower() and needle not in player_id.lower() and needle not in (team_code or "").lower():
                    continue
                identity_key = player_id if self.players_keyed_by_id else " ".join(name.casefold().split())
                priority = id_candidates.index(id_col)
                item = found.setdefault(
                    identity_key,
                    {"player_id": player_id, "id_priority": priority, "name": name, "teams": set(), "positions": set(), "seasons": set(),
                     "domain_seasons": None},
                )
                if gated:
                    domains = item["domain_seasons"] = item["domain_seasons"] or {domain: set() for domain in PLAYER_DOMAIN_ACTIVITY}
                    for domain in PLAYER_DOMAIN_ACTIVITY:
                        if row[f"__active_{domain}"]:
                            domains[domain].add(season)
                if priority < item["id_priority"]:
                    item.update(player_id=player_id, id_priority=priority, name=name)
                item["seasons"].add(season)
                if team_code:
                    item["teams"].add(team_code)
                if position_col and row.get(position_col):
                    item["positions"].add(str(row[position_col]))
        players = [
            PlayerOption(
                player_id=item["player_id"],
                name=item["name"],
                teams=sorted(item["teams"]),
                positions=sorted(item["positions"]),
                seasons=sorted(item["seasons"]),
                seasons_by_domain={domain: sorted(seasons) for domain, seasons in (item["domain_seasons"] or {}).items()},
            )
            for _identity, item in sorted(found.items(), key=lambda pair: pair[1]["name"])
            if item["teams"]
        ]
        return players

    def default_plan(self, request: AnalysisRequest) -> AnalysisPlan:
        calls = [
            PlannedToolCall(tool="validate_analysis_scope", arguments={}, purpose=f"Validate the {_lg()} subject, data, and segments."),
            PlannedToolCall(tool="compare_time_windows", arguments={}, purpose=f"Compare selected {_lg()} metrics across the two windows."),
            PlannedToolCall(
                tool="find_representative_possessions", arguments={}, purpose="Attach representative and counterexample evidence."
            ),
        ]
        planned_metrics = self._selected_metrics(request)
        if all(metric in PUBLISHED_STATS for metric in planned_metrics):
            # Published season statistics are season totals: no games, splits or league ranks are rebuilt from them.
            payload = {"sport": self.sport_id, "question": request.question, "scope": request.scope.model_dump(),
                       "subject": request.subject.model_dump() if request.subject else None}
            return AnalysisPlan(plan_id=stable_id("plan", payload), question=request.question, scope=request.scope, calls=calls)
        lineup_analysis = request.analysis_domain in {"lineups", "impact"} and any(metric.startswith("lineup_") for metric in planned_metrics)
        if not lineup_analysis:
            calls.extend(
                [
                    PlannedToolCall(tool="analyze_game_trends", arguments={}, purpose="Measure game-level variation and sample context."),
                    PlannedToolCall(tool="rank_game_outliers", arguments={}, purpose="Identify games that materially shaped the result."),
                ]
            )
        if request.analysis_domain == "shooting":
            calls.append(PlannedToolCall(tool="compare_shot_profiles", arguments={}, purpose="Explain changes in shot mix and conversion."))
            calls.append(PlannedToolCall(tool="decompose_metric_change", arguments={},
                                         purpose="Split the points-per-shot change into shot mix and shot-making."))
        if not lineup_analysis:
            calls.append(PlannedToolCall(tool="analyze_situational_split", arguments={"splits": self._splits(request)},
                                         purpose="Compare venue, rest, opponent, and game-state situations in both windows."))
        if request.subject and request.subject.type == "player" and not lineup_analysis:
            calls.append(PlannedToolCall(tool="compare_player_usage", arguments={}, purpose="Separate changes in role from efficiency."))
        if lineup_analysis:
            calls.append(PlannedToolCall(tool="analyze_lineup_performance", arguments={}, purpose="Compare five-player-unit results."))
        if request.subject and request.subject.type == "team" and not lineup_analysis:
            calls.extend(
                [
                    PlannedToolCall(tool="benchmark_against_league", arguments={}, purpose="Place the result in league context."),
                    PlannedToolCall(tool="adjust_for_opponents", arguments={},
                                    purpose="Describe the opponents faced and estimate opponent-adjusted ratings."),
                ]
            )
            if request.analysis_domain in POSSESSION_DOMAINS:
                calls.append(PlannedToolCall(tool="compare_possession_outcomes", arguments={},
                                             purpose="Compare how possessions ended, estimated from play-by-play."))
        payload = {
            "sport": self.sport_id,
            "question": request.question,
            "scope": request.scope.model_dump(),
            "subject": request.subject.model_dump() if request.subject else None,
        }
        return AnalysisPlan(plan_id=stable_id("plan", payload), question=request.question, scope=request.scope, calls=calls)

    @staticmethod
    def _validate_date_windows(request: AnalysisRequest, supplemental: dict[str, dict[int, pl.DataFrame]]) -> None:
        """Custom date windows must fall within the synced schedule of the window's season."""
        for name, window in (("baseline", request.scope.baseline), ("comparison", request.scope.comparison)):
            if not (window.start_date or window.end_date):
                continue
            label = f"{window.season - 1}–{str(window.season)[-2:]}"
            schedule = supplemental.get("schedules", {}).get(window.season, pl.DataFrame())
            if schedule.is_empty():
                raise ValueError(f"the {name} date range needs the synced {label} {_lg()} schedule to validate its dates")
            segment = _effective_segment(_window_segment(window), request.scope.season_type)
            if not segment_game_ids(schedule, window.season, segment):
                raise ValueError(f"no {label} {_lg()} games in the synced schedule fall between {window.start_date or 'the season start'} "
                                 f"and {window.end_date or 'the season end'} for the {name} window")

    @staticmethod
    def _validate_published_scope(request: AnalysisRequest) -> None:
        """Published season statistics are whole-season figures: they cannot be cut to segments or dates."""
        scope = request.scope
        if scope.comparison_design not in {"full_seasons", "head_to_head"} or any(
                window.start_date or window.end_date or (window.segment or "full_season") != "full_season"
                for window in (scope.baseline, scope.comparison)):
            raise ValueError("Published season statistics require full-season comparisons without segments or date filters")

    @staticmethod
    def _selected_metrics(request: AnalysisRequest) -> list[str]:
        """Requested metrics, or the domain defaults this subject type can measure (turnover rate is team-only)."""
        if request.metrics:
            return list(request.metrics)
        subject_type = request.subject.type if request.subject else "team"
        defaults = DEFAULTS.get(request.analysis_domain, DEFAULTS["offense"])
        return [name for name in defaults if subject_type in METRICS[name][3]] or defaults

    @staticmethod
    def _splits(request: AnalysisRequest) -> list[str]:
        unknown = sorted(set(request.splits) - set(SPLIT_DIMENSIONS))
        if unknown:
            raise ValueError(f"unsupported {_lg()} split dimensions: {unknown}")
        if request.analysis_domain == "defense" and request.subject and request.subject.type == "player":
            return list(request.splits) or DEFAULT_SPLITS  # a player's own shots say nothing about their defense
        return list(request.splits) or DEFAULT_SPLITS_BY_DOMAIN.get(request.analysis_domain, DEFAULT_SPLITS)

    @staticmethod
    def _window_frame(
            request: AnalysisRequest,
            season: int,
            segment: str,
            supplemental: dict[str, dict[int, pl.DataFrame]],
    ) -> pl.DataFrame:
        subject = request.subject
        dataset = "team_boxscores" if subject is None or subject.type == "team" else "player_boxscores"
        frame = supplemental.get(dataset, {}).get(season, pl.DataFrame())
        if frame.is_empty():
            return frame
        if subject is None or subject.type == "team":
            # ESPN rows record GS/NY/SA/NO/UTAH; match every spelling of the canonical franchise,
            # after attaching the opponent's same-game row for possession and four-factor metrics.
            frame = filter_team(with_opponents(frame), subject.id if subject else request.scope.team)
        else:
            player = str(subject.id)
            if "player_id" in frame.columns:
                frame = frame.filter(pl.col("player_id").cast(pl.String) == player)
            elif "athlete_id" in frame.columns:
                frame = frame.filter(pl.col("athlete_id").cast(pl.String) == player)
            if subject.team_id:
                frame = filter_team(frame, subject.team_id)
            # Did-not-play rows are box-score placeholders; counting them deflates every per-game rate.
            if "did_not_play" in frame.columns:
                frame = frame.filter(~pl.col("did_not_play").cast(pl.Boolean, strict=False).fill_null(False))
            if "minutes" in frame.columns and frame.get_column("minutes").drop_nulls().len():
                frame = frame.filter(_numeric(frame, "minutes").fill_null(0) > 0)
            frame = _with_team_context(frame, supplemental, season)
        segment = _effective_segment(segment, request.scope.season_type)
        schedule = supplemental.get("schedules", {}).get(season, pl.DataFrame())
        game_ids = segment_game_ids(schedule, season, segment)
        if game_ids and "game_id" in frame.columns:
            frame = frame.filter(pl.col("game_id").cast(pl.String).is_in(game_ids))
        elif segment in {"regular_season", "playoffs"} and "season_type" in frame.columns:
            frame = frame.filter(pl.col("season_type") == (2 if segment == "regular_season" else 3))
        elif segment != "full_season" and not game_ids:
            return frame.head(0)
        return frame

    def analyze(
            self,
            request: AnalysisRequest,
            datasets: dict[int, pl.DataFrame],
            manifests: dict[int, DatasetManifest],
            supplemental: dict[str, dict[int, pl.DataFrame]] | None = None,
            supplemental_manifests: dict[str, dict[int, DatasetManifest]] | None = None,
    ) -> NBAAnalysisResult:
        supplemental = dict(supplemental or {})
        supplemental_manifests = dict(supplemental_manifests or {})
        mislabeled = sorted({manifest.dataset for per_season in supplemental_manifests.values() for manifest in per_season.values()
                             if not season_label_verified(manifest)})
        for dataset in mislabeled:
            # Data from the following season under this season's label must never be measured.
            supplemental.pop(dataset, None)
            supplemental_manifests.pop(dataset, None)
        subject = request.subject
        if subject is None:
            raise ValueError(f"{_lg()} investigations require a team or player subject")
        baseline_segment = _window_segment(request.scope.baseline)
        comparison_segment = _window_segment(request.scope.comparison)
        self._validate_date_windows(request, supplemental)
        selected_metrics = self._selected_metrics(request)
        published_only = all(name in PUBLISHED_STATS for name in selected_metrics)
        if any(name in PUBLISHED_STATS for name in selected_metrics):
            self._validate_published_scope(request)
        baseline = self._window_frame(request, request.scope.baseline.season, baseline_segment, supplemental)
        comparison = self._window_frame(request, request.scope.comparison.season, comparison_segment, supplemental)
        if (baseline.is_empty() or comparison.is_empty()) and not published_only:
            raise ValueError(f"each {_lg()} comparison window requires synced box scores and at least one qualifying game")
        subject_type = subject.type
        unknown = sorted(set(selected_metrics) - set(METRICS))
        if unknown:
            raise ValueError(f"unsupported {_lg()} metrics: {unknown}")
        incompatible = [name for name in selected_metrics if subject_type not in METRICS[name][3]]
        if incompatible:
            raise ValueError(f"metrics are incompatible with a {_lg()} {subject_type} subject: {incompatible}")
        selected_splits = self._splits(request)
        lineup_source: dict[str, Any] | None = None
        # Game-level metrics (plus/minus per game) keep the box-score windows when lineup units replace them.
        box_windows = (baseline, comparison)
        if request.analysis_domain in {"lineups", "impact"} and any(name.startswith("lineup_") for name in selected_metrics):
            (baseline, comparison), lineup_source = self._lineup_windows(
                request, datasets, supplemental,
                [(request.scope.baseline.season, baseline_segment), (request.scope.comparison.season, comparison_segment)])
        all_manifests = list(manifests.values()) + [
            manifest for per_season in supplemental_manifests.values() for manifest in per_season.values()
        ]
        extra_caveats: list[str] = []
        on_court: list[pl.DataFrame] | None = None
        if subject_type == "player" and "on_court_defensive_rating" in selected_metrics:
            try:
                on_court, on_court_source = self._lineup_windows(
                    request, datasets, supplemental,
                    [(request.scope.baseline.season, baseline_segment), (request.scope.comparison.season, comparison_segment)])
            except ValueError:
                extra_caveats.append("On-court defensive rating needs the NBA Stats lineup package or play-by-play with box-score "
                                     "starters for both windows; it was omitted.")
            else:
                if on_court_source["source"] != "nba_stats_lineups":
                    extra_caveats.append(
                        f"On-court units were rebuilt from play-by-play substitutions; {on_court_source['resolved_share']:.0%} of "
                        "periods resolved a full five for both teams, and unresolved periods are excluded.")
        published = ({season: _published_rows(supplemental, season, subject)
                      for season in {request.scope.baseline.season, request.scope.comparison.season}}
                     if any(name in PUBLISHED_STATS for name in selected_metrics) else {})

        def window_value(frame: pl.DataFrame, index: int, season: int, metric: str) -> float | None:
            if metric in PUBLISHED_STATS:
                return _published_value(published[season], metric, subject_type)
            if metric == "on_court_defensive_rating":
                return _metric(on_court[index], "lineup_def_rating", "team") if on_court else None
            if lineup_source and not metric.startswith("lineup_"):
                frame = box_windows[index]
            return _metric(frame, metric, subject_type)

        def window_sample(frame: pl.DataFrame, index: int, season: int, metric: str) -> int:
            if metric in PUBLISHED_STATS:
                return _published_games(published[season], subject_type)
            if metric == "on_court_defensive_rating" and on_court:
                weight = next((column for column in ("poss", "min") if column in on_court[index].columns), None)
                return int(_sum(on_court[index], weight) or 0) if weight else on_court[index].height
            if lineup_source and not metric.startswith("lineup_"):
                frame = box_windows[index]
            return _sample_size(frame, metric)

        started_at, started = datetime.now(UTC), perf_counter()
        parameters = {
            "sport": self.sport_id,
            "subject": subject.model_dump(),
            "baseline": request.scope.baseline.model_dump(),
            "comparison": request.scope.comparison.model_dump(),
            "metrics": selected_metrics,
        }
        execution_id = stable_id("execution", {"tool": "compare_time_windows", **parameters})
        aggregate: list[AggregateEvidence] = []
        for metric_name in selected_metrics:
            baseline_value = window_value(baseline, 0, request.scope.baseline.season, metric_name)
            comparison_value = window_value(comparison, 1, request.scope.comparison.season, metric_name)
            if baseline_value is None or comparison_value is None:
                continue
            payload = {**parameters, "metric": metric_name, "baseline_value": baseline_value, "comparison_value": comparison_value}
            season_figure = metric_name in PUBLISHED_STATS or metric_name == "on_court_defensive_rating"
            low, high = (None, None) if season_figure else _difference_interval(
                _metric_game_values(baseline, metric_name, subject_type),
                _metric_game_values(comparison, metric_name, subject_type),
            )
            if metric_name in PUBLISHED_STATS:
                metric_caveats = ["ESPN's published season figure, kept separate from box-score rebuilds; it has no game-level "
                                  "interval and is not split by segment."]
                if subject_type == "player":
                    metric_caveats.append("A player's published season figures cover every team the player appeared for that season.")
            elif metric_name == "on_court_defensive_rating":
                metric_caveats = ["Possession-weighted defensive rating of the five-player units the player was part of: an on-court "
                                  "association shared with four teammates, not individual defense."]
            elif metric_name.startswith("lineup_"):
                metric_caveats = ["Lineup ratings are possession-weighted associations for canonical five-player units."]
            else:
                metric_caveats = ["The interval is a descriptive normal approximation over games, not a causal estimate."
                                  if low is not None else "The sample does not support a game-level uncertainty interval."]
            aggregate.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", payload),
                    metric=metric_name,
                    label=METRICS[metric_name][0],
                    value=round(comparison_value - baseline_value, 6),
                    baseline_value=round(baseline_value, 6),
                    comparison_value=round(comparison_value, 6),
                    unit=_metric_unit(metric_name),
                    sample_size=window_sample(comparison, 1, request.scope.comparison.season, metric_name),
                    context={"baseline_sample": window_sample(baseline, 0, request.scope.baseline.season, metric_name),
                             "comparison_sample": window_sample(comparison, 1, request.scope.comparison.season, metric_name),
                             "sample_definition": ("published games played" if metric_name in PUBLISHED_STATS
                                                   else "on-court possessions" if metric_name == "on_court_defensive_rating"
                                                   else "Metric-specific sample; consult definition before interpreting its unit."),
                             **({"source": "espn_published_season_stats"} if metric_name in PUBLISHED_STATS else {})},
                    confidence_low=round(low, 4) if low is not None else None,
                    confidence_high=round(high, 4) if high is not None else None,
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=[item.manifest_id for item in all_manifests],
                    tool_execution_id=execution_id,
                    caveats=metric_caveats,
                )
            )
        if not aggregate and published_only:
            raise ValueError("ESPN's published season statistics do not record the selected metrics for this subject in both seasons")
        if not aggregate:
            raise ValueError(f"the selected {_lg()} metrics are unavailable in the synced datasets")
        execution = ToolExecutionRecord(
            execution_id=execution_id,
            tool="compare_time_windows",
            parameters=parameters,
            started_at=started_at,
            duration_ms=int((perf_counter() - started) * 1000),
            result_sha256=_sha([item.model_dump(mode="json") for item in aggregate]),
            dataset_manifest_ids=[item.manifest_id for item in all_manifests],
        )
        play_parameters = {
            "subject": subject.model_dump(),
            "windows": [request.scope.baseline.model_dump(), request.scope.comparison.model_dump()],
            "selection_metric": selected_metrics[0],
            "per_window": 4,
            "selector_version": "diverse-v1",
        }
        play_execution_id = stable_id("execution", {"tool": "find_representative_possessions", **play_parameters})
        play_started_at, play_started = datetime.now(UTC), perf_counter()
        plays = self._representative_plays(
            request,
            datasets[request.scope.comparison.season],
            supplemental,
            manifests[request.scope.comparison.season],
            baseline_frame=datasets[request.scope.baseline.season],
            baseline_manifest=manifests[request.scope.baseline.season],
            metric_label=METRICS[selected_metrics[0]][0],
            execution_id=play_execution_id,
        )
        play_execution = ToolExecutionRecord(
            execution_id=play_execution_id,
            tool="find_representative_possessions",
            parameters=play_parameters,
            started_at=play_started_at,
            duration_ms=int((perf_counter() - play_started) * 1000),
            result_sha256=_sha([item.model_dump(mode="json") for item in plays]),
            dataset_manifest_ids=[item.manifest_id for item in all_manifests],
        )
        endpoint_labels = (
            (str(request.scope.baseline.season), str(request.scope.comparison.season))
            if request.scope.comparison_design == "full_seasons"
            else ("Baseline", "Comparison")
        )
        comparison_values = [
            {"metric": item.label, "window": window, "value": value, "unit": item.unit}
            for item in aggregate
            for window, value in zip(endpoint_labels, (item.baseline_value, item.comparison_value), strict=True)
        ]
        comparison_chart = ChartArtifact(
            chart_id=stable_id("chart", {**parameters, "view": "endpoint-comparison"}),
            title=(
                f"{_lg()} range endpoints"
                if request.scope.comparison_design == "full_seasons"
                else f"{_segment_title(baseline_segment)} vs {_segment_title(comparison_segment)}"
            ),
            specification=metric_row_comparison_spec(
                comparison_values,
                series_field="window",
                series_order=endpoint_labels,
            ),
            evidence_ids=[item.evidence_id for item in aggregate],
        )
        charts = [comparison_chart]
        seasonal_evidence: list[AggregateEvidence] = []
        seasonal_execution: ToolExecutionRecord | None = None
        if request.scope.comparison_design == "full_seasons":
            primary = aggregate[0]
            # Every season in the range is measured for every compared metric, so the report shows the path
            # between the endpoints, not just the endpoints.
            season_started_at, season_started = datetime.now(UTC), perf_counter()
            season_parameters = {**parameters, "seasons": list(request.scope.included_seasons),
                                 "segment": "full_season", "season_type": request.scope.season_type}
            season_execution_id = stable_id("execution", {"tool": "analyze_season_trends", **season_parameters})
            trend_values: list[dict[str, Any]] = []
            for season in request.scope.included_seasons:
                frames: dict[bool, pl.DataFrame | None] = {}
                for item in aggregate:
                    if item.metric == "on_court_defensive_rating":
                        continue
                    if item.metric in PUBLISHED_STATS:
                        rows = _published_rows(supplemental, season, subject)
                        value, sample = _published_value(rows, item.metric, subject_type), _published_games(rows, subject_type)
                        if value is None:
                            continue
                        season_label = f"{season - 1}–{str(season)[-2:]}"
                        payload = {"tool": "analyze_season_trends", **season_parameters, "season": season, "metric": item.metric}
                        seasonal_evidence.append(AggregateEvidence(
                            evidence_id=stable_id("evidence", payload), metric=f"seasonal_{item.metric}",
                            label=f"{season} · {item.label}", value=round(value, 6), unit=item.unit, sample_size=sample,
                            row_set_sha256=_sha(payload), tool_execution_id=season_execution_id,
                            dataset_manifest_ids=[manifest.manifest_id for manifest in all_manifests if manifest.season in {season, 0}],
                            context={"season": season, "season_label": season_label, "metric": item.metric,
                                     "sample_definition": "published games played", "source": "espn_published_season_stats"}))
                        if item.metric == primary.metric:
                            trend_values.append({"series": primary.label, "season": season, "season_label": season_label,
                                                 "value": value})
                        continue
                    lineup = item.metric.startswith("lineup_")
                    if lineup not in frames:
                        try:
                            frames[lineup] = (self._lineup_windows(request, datasets, supplemental, [(season, "full_season")],
                                                                   lineup_source["source"] if lineup_source else None)[0][0]
                                              if lineup else self._window_frame(request, season, "full_season", supplemental))
                        except ValueError:
                            frames[lineup] = None
                    season_frame = frames[lineup]
                    if season_frame is None or season_frame.is_empty():
                        continue
                    value = _metric(season_frame, item.metric, subject_type)
                    if value is None or not math.isfinite(value):
                        continue
                    season_label = f"{season - 1}–{str(season)[-2:]}"
                    payload = {"tool": "analyze_season_trends", **season_parameters, "season": season, "metric": item.metric}
                    seasonal_evidence.append(AggregateEvidence(
                        evidence_id=stable_id("evidence", payload), metric=f"seasonal_{item.metric}",
                        label=f"{season} · {item.label}", value=round(value, 6), unit=item.unit,
                        sample_size=_sample_size(season_frame, item.metric), row_set_sha256=_sha(payload),
                        dataset_manifest_ids=[manifest.manifest_id for manifest in all_manifests
                                              if manifest.season in {season, 0}],
                        tool_execution_id=season_execution_id,
                        context={"season": season, "season_label": season_label, "metric": item.metric,
                                 "sample_definition": "games" if not lineup else "lineup possessions"}))
                    if item.metric == primary.metric:
                        trend_values.append({"series": primary.label, "season": season, "season_label": season_label,
                                             "value": value})
            seasonal_execution = ToolExecutionRecord(
                execution_id=season_execution_id, tool="analyze_season_trends", parameters=season_parameters,
                started_at=season_started_at, duration_ms=int((perf_counter() - season_started) * 1000),
                result_sha256=_sha([item.model_dump(mode="json") for item in seasonal_evidence]),
                dataset_manifest_ids=[manifest.manifest_id for manifest in all_manifests])
            # The metric chart plots every season of the range, not only its two endpoints.
            range_spec, range_evidence_ids = season_range_comparison_spec(
                aggregate, seasonal_evidence,
                {season: f"{season - 1}–{str(season)[-2:]}" for season in request.scope.included_seasons},
                request.scope.baseline.season, request.scope.comparison.season)
            charts[0] = comparison_chart.model_copy(update={
                "chart_id": stable_id("chart", {**parameters, "view": "season-range-comparison"}),
                "title": f"{_lg()} season-by-season comparison", "specification": range_spec, "evidence_ids": range_evidence_ids})
            if trend_values:
                charts.append(
                    ChartArtifact(
                        chart_id=stable_id("chart", {**parameters, "view": "season-trend", "metric": primary.metric}),
                        title=f"Season-by-season {primary.label}",
                        specification={
                            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                            "data": {"values": trend_values},
                            "mark": {"type": "line", "point": True},
                            "encoding": {
                                "x": {"field": "season", "type": "ordinal", "sort": "ascending"},
                                "y": {"field": "value", "type": "quantitative", "axis": {"title": primary.label}},
                                "color": {"field": "series", "type": "nominal", "legend": None},
                                "tooltip": [
                                    {"field": "season", "type": "ordinal", "title": "Season"},
                                    {"field": "series", "type": "nominal", "title": "Metric"},
                                    {"field": "value", "type": "quantitative", "title": primary.label},
                                ],
                            },
                        },
                        evidence_ids=[primary.evidence_id, *(item.evidence_id for item in seasonal_evidence
                                                             if item.metric == f"seasonal_{primary.metric}")],
                    )
                )
        executions = [execution, play_execution, *([seasonal_execution] if seasonal_execution else [])]
        aggregate.extend(seasonal_evidence)
        if any(item.metric.startswith("lineup_") for item in aggregate):
            lineup_evidence, lineup_execution, lineup_chart = self._lineup_analysis(request, baseline, comparison, all_manifests,
                                                                                    lineup_source)
            if not lineup_evidence:
                raise ValueError("lineup analysis did not produce unit-level evidence from the synced lineup package")
            aggregate.extend(lineup_evidence)
            executions.append(lineup_execution)
            charts.append(lineup_chart)
        elif box_metrics := [name for name in selected_metrics
                             if name not in PUBLISHED_STATS and name != "on_court_defensive_rating"]:
            diagnostic_evidence, diagnostic_executions, diagnostic_charts = self._game_and_league_analysis(
                request, baseline, comparison, supplemental, all_manifests, box_metrics[0], box_metrics
            )
            aggregate.extend(diagnostic_evidence)
            executions.extend(diagnostic_executions)
            charts.extend(diagnostic_charts)
            split_evidence, split_execution = self._situational_split_analysis(
                request, baseline, comparison, datasets, supplemental, all_manifests, box_metrics[0], selected_splits
            )
            aggregate.extend(split_evidence)
            executions.append(split_execution)
            if subject.type == "player":
                usage_evidence, usage_execution = self._player_usage_analysis(request, baseline, comparison, all_manifests)
                aggregate.extend(usage_evidence)
                executions.append(usage_execution)
            if request.analysis_domain == "shooting":
                shot_evidence, shot_executions, shot_charts = self._shot_profile_analysis(request, datasets, supplemental, all_manifests)
                aggregate.extend(shot_evidence)
                executions.extend(shot_executions)
                charts.extend(shot_charts)
            if subject.type == "team" and request.analysis_domain in POSSESSION_DOMAINS:
                possession_result = self._possession_outcome_analysis(request, baseline, comparison, datasets, all_manifests)
                if possession_result:
                    aggregate.extend(possession_result[0])
                    executions.append(possession_result[1])
                    charts.append(possession_result[2])
        caveats = [
            "SportsDataverse bulk releases are authoritative for this investigation"
            + ("; live NBA Stats data is optional." if _lg() == "NBA" else "."),
            "Detailed segments are shown only when schedule labels or reviewed milestone dates resolve them.",
        ]
        if mislabeled:
            caveats.append(f"NBA Stats packages {mislabeled} were downloaded before season labels were corrected and hold the "
                           "following season's data; they were excluded. Download them again to use them.")
        if lineup_source and lineup_source["source"] != "nba_stats_lineups":
            caveats.append(
                f"Lineups were rebuilt from play-by-play substitutions; {lineup_source['resolved_share']:.0%} of periods resolved "
                "a full five for both teams, and unresolved periods are excluded.")
        if any(item.partition_key for item in all_manifests):
            caveats.append("League ranks require a full-league download and are omitted for team-scoped data.")
        caveats.extend(extra_caveats)
        if published:
            caveats.append("Published season statistics are ESPN's own season figures; they are compared only across full seasons "
                           "and are not rebuilt from or mixed with box-score totals.")
        return NBAAnalysisResult(aggregate, plays, charts, executions, caveats)

    def _possession_outcome_analysis(
            self,
            request: AnalysisRequest,
            baseline: pl.DataFrame,
            comparison: pl.DataFrame,
            datasets: dict[int, pl.DataFrame],
            manifests: list[DatasetManifest],
    ) -> tuple[list[AggregateEvidence], ToolExecutionRecord, ChartArtifact] | None:
        """How the subject's possessions (team defense: the opponents' possessions) ended in each window."""
        started_at, started = datetime.now(UTC), perf_counter()
        team = _team(request.subject.id) or str(request.subject.id)
        side = "defense" if request.analysis_domain == "defense" else "offense"
        results = []
        for window, frame in ((request.scope.baseline, baseline), (request.scope.comparison, comparison)):
            game_ids = ({str(value) for value in frame.get_column("game_id").drop_nulls().to_list()}
                        if "game_id" in frame.columns else set())
            results.append(possession_outcomes(datasets.get(window.season, pl.DataFrame()), game_ids, team, side))
        before, after = results
        if before is None or after is None:
            return None
        manifest_ids = [item.manifest_id for item in manifests]
        params = {"team": team, "side": side, "windows": [request.scope.baseline.model_dump(), request.scope.comparison.model_dump()],
                  "transition_seconds": 8, "estimator": "play-by-play-event-order-v1"}
        execution_id = stable_id("execution", {"tool": "compare_possession_outcomes", **params})
        whose = "Opponent possessions" if side == "defense" else "Possessions"
        evidence = []
        for metric, (label, unit) in OUTCOME_METRICS.items():
            payload = {**params, "metric": metric, "baseline": before[metric], "comparison": after[metric]}
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=f"{'opponent_' if side == 'defense' else ''}{metric}",
                label=f"{label} (opponent possessions)" if side == "defense" else label,
                value=round(after[metric] - before[metric], 6), baseline_value=round(before[metric], 6),
                comparison_value=round(after[metric], 6), unit=unit, sample_size=after["possessions"],
                row_set_sha256=_sha(payload), dataset_manifest_ids=manifest_ids, tool_execution_id=execution_id,
                context={"baseline_possessions": before["possessions"], "comparison_possessions": after["possessions"],
                         "baseline_games": before["games"], "comparison_games": after["games"], "side": side,
                         "sample_definition": "possessions estimated from play-by-play event order"},
                caveats=["Possessions are estimated from the order of recorded play-by-play events, not an official possession "
                         "log; transition means a live-ball start (defensive rebound or steal) with a shot, score or turnover "
                         "within 8 seconds."]))
        rows = [{"metric": item.label, "window": window, "value": value, "unit": item.unit}
                for item in evidence if item.unit == "rate"
                for window, value in (("Baseline", item.baseline_value), ("Comparison", item.comparison_value))]
        chart = ChartArtifact(
            chart_id=stable_id("chart", {**params, "view": "possession-outcomes"}),
            title=f"{whose}: how they ended",
            specification=metric_row_comparison_spec(rows, series_field="window", series_order=("Baseline", "Comparison")),
            evidence_ids=[item.evidence_id for item in evidence])
        execution = ToolExecutionRecord(
            execution_id=execution_id, tool="compare_possession_outcomes", parameters=params, started_at=started_at,
            duration_ms=int((perf_counter() - started) * 1000), result_sha256=_sha([item.model_dump(mode="json") for item in evidence]),
            dataset_manifest_ids=manifest_ids)
        return evidence, execution, chart

    @staticmethod
    def _player_usage_analysis(
            request: AnalysisRequest,
            baseline: pl.DataFrame,
            comparison: pl.DataFrame,
            manifests: list[DatasetManifest],
    ) -> tuple[list[AggregateEvidence], ToolExecutionRecord]:
        started_at, started = datetime.now(UTC), perf_counter()
        manifest_ids = [item.manifest_id for item in manifests]
        parameters = {
            "subject": request.subject.model_dump() if request.subject else None,
            "baseline": request.scope.baseline.model_dump(),
            "comparison": request.scope.comparison.model_dump(),
        }
        execution_id = stable_id("execution", {"tool": "compare_player_usage", **parameters})
        evidence = []
        definitions = (
            ("minutes_per_game", "Minutes per game"),
            ("usage_proxy", "Offensive involvement per minute"),
            ("usage_rate", "Usage rate"),
            ("assists_per_game", "Assists per game"),
            ("turnovers_per_game", "Turnovers per game"),
        )
        for metric, label in definitions:
            before, after = _metric(baseline, metric, "player"), _metric(comparison, metric, "player")
            if before is None or after is None:
                continue
            payload = {**parameters, "metric": metric, "baseline": before, "comparison": after}
            evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", payload),
                    metric=f"usage_{metric}",
                    label=label,
                    value=round(after - before, 4),
                    baseline_value=round(before, 4),
                    comparison_value=round(after, 4),
                    unit=_metric_unit(metric),
                    sample_size=_sample_size(comparison, metric),
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=manifest_ids,
                    tool_execution_id=execution_id,
                )
            )
        execution = ToolExecutionRecord(
            execution_id=execution_id,
            tool="compare_player_usage",
            parameters=parameters,
            started_at=started_at,
            duration_ms=int((perf_counter() - started) * 1000),
            result_sha256=_sha([item.model_dump(mode="json") for item in evidence]),
            dataset_manifest_ids=manifest_ids,
        )
        return evidence, execution

    @staticmethod
    def _lineup_analysis(
            request: AnalysisRequest,
            baseline: pl.DataFrame,
            comparison: pl.DataFrame,
            manifests: list[DatasetManifest],
            source: dict[str, Any] | None = None,
    ) -> tuple[list[AggregateEvidence], ToolExecutionRecord, ChartArtifact]:
        started_at, started = datetime.now(UTC), perf_counter()
        manifest_ids = [item.manifest_id for item in manifests]
        rebuilt = bool(source) and source["source"] != "nba_stats_lineups"

        def units(frame: pl.DataFrame) -> dict[str, dict[str, Any]]:
            result: dict[str, dict[str, Any]] = {}
            groups = frame.partition_by("group_id", maintain_order=True) if "group_id" in frame.columns else [frame]
            for group in groups:
                row = group.row(0, named=True)
                group_id = str(row.get("group_id") or row.get("group_name") or "")
                if not group_id:
                    continue
                result[group_id] = {
                    "group_id": group_id,
                    "players": str(row.get("group_name") or group_id).replace(" - ", ", "),
                    "minutes": float(_sum(group, "min") or 0),
                    "possessions": float(_sum(group, "poss") or 0),
                    "off_rating": _metric(group, "lineup_off_rating", "team"),
                    "def_rating": _metric(group, "lineup_def_rating", "team"),
                    "net_rating": _metric(group, "lineup_net_rating", "team"),
                }
            return result

        before, after = units(baseline), units(comparison)
        combined: list[dict[str, Any]] = []
        for group_id in sorted(before.keys() | after.keys()):
            old, new = before.get(group_id), after.get(group_id)
            current = new or old or {}
            status = "returning" if old and new else "new" if new else "departed"
            combined.append(
                {
                    **current,
                    "status": status,
                    "baseline_net_rating": old.get("net_rating") if old else None,
                    "comparison_net_rating": new.get("net_rating") if new else None,
                    "net_rating_change": (
                        new["net_rating"] - old["net_rating"]
                        if old and new and old.get("net_rating") is not None and new.get("net_rating") is not None
                        else None
                    ),
                    "estimated_net_points": (
                        current.get("net_rating") * current.get("possessions", 0) / 100 if current.get("net_rating") is not None else None
                    ),
                }
            )
        ranked: list[dict[str, Any]] = []

        def sample_key(row: dict[str, Any]) -> float:
            return row.get("possessions", 0) or row.get("minutes", 0)

        total_sample = max(sum(sample_key(row) for row in before.values()), sum(sample_key(row) for row in after.values()))
        material_threshold = max(50.0, total_sample * 0.02)
        credible = [row for row in combined if sample_key(row) >= material_threshold]
        candidate_groups = [sorted(combined, key=sample_key, reverse=True)[:3]]
        for status in ("new", "departed", "returning"):
            candidate_groups.append(sorted((row for row in credible if row["status"] == status), key=sample_key, reverse=True)[:1])
        candidate_groups.extend(
            [
                sorted(credible, key=lambda row: row.get("net_rating") if row.get("net_rating") is not None else -math.inf, reverse=True)[:2],
                sorted(credible, key=lambda row: row.get("net_rating") if row.get("net_rating") is not None else math.inf)[:2],
                sorted(credible, key=lambda row: abs(row.get("net_rating_change") or 0), reverse=True)[:2],
            ]
        )
        for candidates in candidate_groups:
            for row in candidates:
                if row["group_id"] not in {item["group_id"] for item in ranked}:
                    ranked.append(row)
        ranked = ranked[:8]
        parameters = {
            "subject": request.subject.model_dump() if request.subject else None,
            "baseline": request.scope.baseline.model_dump(),
            "comparison": request.scope.comparison.model_dump(),
            "canonicalization": source["source"] if rebuilt else "advanced/preferred-per-mode/unique-group-v1",
            **({"coverage": source["coverage"]} if rebuilt else {}),
            "material_sample_threshold": round(material_threshold, 2),
        }
        execution_id = stable_id("execution", {"tool": "analyze_lineup_performance", **parameters})
        evidence = []
        for row in ranked:
            payload = {**parameters, **row}
            evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", payload),
                    metric="lineup_unit",
                    label=f"Five-player unit: {row['players']}",
                    value=row.get("net_rating_change") if row["status"] == "returning" else row.get("net_rating"),
                    baseline_value=row.get("baseline_net_rating"),
                    comparison_value=row.get("comparison_net_rating"),
                    unit="net points per 100 possessions",
                    sample_size=round(row.get("possessions") or row.get("minutes") or 0),
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=manifest_ids,
                    tool_execution_id=execution_id,
                    context=row,
                    caveats=["Lineup results describe association, not an isolated player effect."
                             + (" Units were rebuilt from play-by-play substitutions; unresolved periods are excluded." if rebuilt else "")],
                )
            )
        execution = ToolExecutionRecord(
            execution_id=execution_id,
            tool="analyze_lineup_performance",
            parameters=parameters,
            started_at=started_at,
            duration_ms=int((perf_counter() - started) * 1000),
            result_sha256=_sha([item.model_dump(mode="json") for item in evidence]),
            dataset_manifest_ids=manifest_ids,
        )
        chart_rows = [
            {"lineup": row["players"], "net_rating": row.get("net_rating"), "status": row["status"], "possessions": row["possessions"]}
            for row in ranked
            if row.get("net_rating") is not None
        ]
        chart = ChartArtifact(
            chart_id=stable_id("chart", {**parameters, "view": "lineup-units"}),
            title="Five-player lineup performance",
            specification={
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "data": {"values": chart_rows},
                "mark": "bar",
                "encoding": {
                    "y": {"field": "lineup", "type": "nominal", "sort": "-x", "axis": {"title": None, "labelLimit": 260}},
                    "x": {"field": "net_rating", "type": "quantitative", "axis": {"title": "Net rating"}},
                    "color": {"field": "status", "type": "nominal"},
                    "tooltip": [
                        {"field": "lineup", "type": "nominal", "title": "Players"},
                        {"field": "status", "type": "nominal", "title": "Window status"},
                        {"field": "possessions", "type": "quantitative", "title": "Possessions"},
                        {"field": "net_rating", "type": "quantitative", "title": "Net rating"},
                    ],
                },
            },
            evidence_ids=[item.evidence_id for item in evidence],
        )
        return evidence, execution, chart

    @staticmethod
    def _game_trend_evidence(metric: str, before: list[float], after: list[float], after_rows: list[dict[str, Any]],
                             params: dict[str, Any], manifest_ids: list[str], execution_id: str) -> list[AggregateEvidence]:
        """Rolling form, whether the change holds across blocks of games, and a descriptive change point."""
        label, unit = METRICS[metric][0], _metric_unit(metric)
        evidence = []
        recent = rolling_mean(after)[-1] if after else None
        if recent is not None:
            payload = {**params, "kind": "rolling", "games": ROLLING_GAMES}
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=f"{metric}_rolling_average",
                label=f"Last {ROLLING_GAMES} games vs comparison window: {label}", value=round(recent - statistics.mean(after), 4),
                baseline_value=round(statistics.mean(after), 4), comparison_value=round(recent, 4), unit=unit,
                sample_size=ROLLING_GAMES, row_set_sha256=_sha(payload), dataset_manifest_ids=manifest_ids,
                tool_execution_id=execution_id, context={"games": ROLLING_GAMES, "window_games": len(after)},
                caveats=["Trailing average of the final games in chronological order; a short sample."]))
        pattern = trend_pattern(before, after)
        if pattern:
            payload = {**params, "kind": "pattern", **pattern}
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=f"{metric}_trend_pattern",
                label=f"Game-block change pattern: {pattern['classification']}", value=round(pattern["agreement_rate"], 4),
                baseline_value=round(statistics.mean(before), 4), comparison_value=round(statistics.mean(after), 4),
                unit="share of aligned game blocks matching the overall direction", sample_size=pattern["blocks"],
                row_set_sha256=_sha(payload), dataset_manifest_ids=manifest_ids, tool_execution_id=execution_id, context=pattern,
                caveats=[f"Windows are split into consecutive {pattern['block_games']}-game blocks aligned by position; "
                         "this is descriptive, not a significance test."]))
        point = change_point(after)
        if point:
            boundary = after_rows[point["index"]]
            payload = {**params, "kind": "change_point", "index": point["index"]}
            date_text = f" ({boundary.get('game_date')})" if boundary.get("game_date") else ""
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=f"{metric}_change_point",
                label=f"Largest shift in the comparison window, from game {point['index'] + 1}{date_text}",
                value=round(point["after"] - point["before"], 4), baseline_value=round(point["before"], 4),
                comparison_value=round(point["after"], 4), unit=unit, sample_size=len(after), row_set_sha256=_sha(payload),
                dataset_manifest_ids=manifest_ids, tool_execution_id=execution_id,
                context={"game_number": point["index"] + 1, "game_id": boundary.get("game_id"), "game_date": boundary.get("game_date"),
                         "games_before": point["index"], "games_after": len(after) - point["index"]},
                caveats=["The boundary is chosen as the split with the largest difference in means, so it overstates "
                         "how sharp the change was; it is descriptive, not causal."]))
        return evidence

    def _game_and_league_analysis(
            self,
            request: AnalysisRequest,
            baseline: pl.DataFrame,
            comparison: pl.DataFrame,
            supplemental: dict[str, dict[int, pl.DataFrame]],
            manifests: list[DatasetManifest],
            metric: str,
            metrics: list[str] | None = None,
    ) -> tuple[list[AggregateEvidence], list[ToolExecutionRecord], list[ChartArtifact]]:
        manifest_ids = [item.manifest_id for item in manifests]
        subject_type = request.subject.type if request.subject else "team"
        before_rows = _metric_game_rows(baseline, metric, subject_type)
        after_rows = _metric_game_rows(comparison, metric, subject_type)
        before = [row["value"] for row in before_rows]
        after = [row["value"] for row in after_rows]
        evidence: list[AggregateEvidence] = []
        executions: list[ToolExecutionRecord] = []
        charts: list[ChartArtifact] = []
        started_at, started = datetime.now(UTC), perf_counter()
        params = {"metric": metric, "windows": [request.scope.baseline.model_dump(), request.scope.comparison.model_dump()]}
        execution_id = stable_id("execution", {"tool": "analyze_game_trends", **params})
        if before and after:
            rows = [
                {**row, "window": window, "game": index + 1, "kind": "Game"}
                for window, values in (("Baseline", before_rows), ("Comparison", after_rows))
                for index, row in enumerate(values)
            ]
            average_label = f"{ROLLING_GAMES}-game average"
            rows.extend(
                {"window": window, "game": index + 1, "kind": average_label, "value": average,
                 "game_date": values[index].get("game_date"), "game_id": values[index].get("game_id"), "opponent": None}
                for window, values in (("Baseline", before_rows), ("Comparison", after_rows))
                for index, average in enumerate(rolling_mean([row["value"] for row in values]))
                if average is not None
            )
            evidence.extend(self._game_trend_evidence(metric, before, after, after_rows, params, manifest_ids, execution_id))
            payload = {**params, "baseline_stdev": statistics.pstdev(before), "comparison_stdev": statistics.pstdev(after)}
            evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", payload),
                    metric=f"{metric}_game_variability",
                    label=f"Game-to-game variability in {METRICS[metric][0]}",
                    value=round(payload["comparison_stdev"], 4),
                    baseline_value=round(payload["baseline_stdev"], 4),
                    comparison_value=round(payload["comparison_stdev"], 4),
                    unit=_metric_unit(metric),
                    sample_size=len(after),
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=manifest_ids,
                    tool_execution_id=execution_id,
                    context={"baseline_games": len(before), "comparison_games": len(after)},
                )
            )
            charts.append(
                ChartArtifact(
                    chart_id=stable_id("chart", {**params, "view": "games"}),
                    title=f"Game-by-game {METRICS[metric][0]}",
                    specification={
                        "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                        "data": {"values": rows},
                        "mark": {"type": "line", "point": {"filled": True, "size": 18}},
                        "encoding": {
                            "x": {"field": "game", "type": "quantitative", "title": "Game in window"},
                            "y": {"field": "value", "type": "quantitative", "title": METRICS[metric][0]},
                            "color": {"field": "window", "type": "nominal"},
                            # Single games are thin and dashed; the trailing average is the solid trend line.
                            "strokeDash": {"field": "kind", "type": "nominal", "title": None,
                                           "scale": {"domain": ["Game", average_label], "range": [[2, 3], [1, 0]]}},
                            "strokeWidth": {"field": "kind", "type": "nominal", "legend": None,
                                            "scale": {"domain": ["Game", average_label], "range": [1, 2.6]}},
                            "tooltip": [
                                {"field": "window", "type": "nominal"},
                                {"field": "kind", "type": "nominal", "title": "Series"},
                                {"field": "game_id", "type": "nominal", "title": "Game"},
                                {"field": "opponent", "type": "nominal", "title": "Opponent"},
                                {"field": "game", "type": "quantitative"},
                                {"field": "value", "type": "quantitative", "title": METRICS[metric][0]},
                            ],
                        },
                    },
                    evidence_ids=[item.evidence_id for item in evidence],
                )
            )
        executions.append(
            ToolExecutionRecord(
                execution_id=execution_id,
                tool="analyze_game_trends",
                parameters=params,
                started_at=started_at,
                duration_ms=int((perf_counter() - started) * 1000),
                result_sha256=_sha(after),
                dataset_manifest_ids=manifest_ids,
            )
        )
        if after:
            higher_is_better = METRICS[metric][5] is not False
            best_selector = max if higher_is_better else min
            worst_selector = min if higher_is_better else max
            best = best_selector(after_rows, key=lambda row: row["value"])
            worst = worst_selector(after_rows, key=lambda row: row["value"])
            outlier_params = {**params, "worst_game": worst, "best_game": best}
            outlier_id = stable_id("execution", {"tool": "rank_game_outliers", **outlier_params})
            evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", outlier_params),
                    metric=f"{metric}_game_range",
                    label=f"Best and worst game: {METRICS[metric][0]}",
                    value=round(max(after) - min(after), 4),
                    baseline_value=round(min(after), 4),
                    comparison_value=round(max(after), 4),
                    unit=_metric_unit(metric),
                    sample_size=len(after),
                    row_set_sha256=_sha(outlier_params),
                    dataset_manifest_ids=manifest_ids,
                    tool_execution_id=outlier_id,
                    context={"worst_game": worst, "best_game": best},
                )
            )
            executions.append(
                ToolExecutionRecord(
                    execution_id=outlier_id,
                    tool="rank_game_outliers",
                    parameters=outlier_params,
                    started_at=started_at,
                    duration_ms=0,
                    result_sha256=_sha(outlier_params),
                    dataset_manifest_ids=manifest_ids,
                )
            )
        if subject_type == "team" and not any(item.partition_key for item in manifests):
            league_evidence, league_executions = self._league_context(request, comparison, supplemental, manifest_ids,
                                                                      metrics or [metric], started_at)
            evidence.extend(league_evidence)
            executions.extend(league_executions)
        return evidence, executions, charts

    @staticmethod
    def _league_teams(request: AnalysisRequest, window: Any, supplemental: dict[str, dict[int, pl.DataFrame]]) -> dict[str, pl.DataFrame]:
        """Every franchise's box-score rows in the window's segment, with opponent rows attached."""
        league = franchise_rows(supplemental.get("team_boxscores", {}).get(window.season, pl.DataFrame()))
        if league.is_empty() or "team_abbreviation" not in league.columns:
            return {}
        schedule = supplemental.get("schedules", {}).get(window.season, pl.DataFrame())
        game_ids = segment_game_ids(schedule, window.season, _effective_segment(_window_segment(window), request.scope.season_type))
        if game_ids and "game_id" in league.columns:
            league = league.filter(pl.col("game_id").cast(pl.String).is_in(sorted(game_ids)))
        league = canonical_column(with_opponents(league), "team_abbreviation", "_franchise")
        return {str(frame[0, "_franchise"]): frame for frame in league.partition_by("_franchise", maintain_order=True)}

    def _league_context(
            self,
            request: AnalysisRequest,
            comparison: pl.DataFrame,
            supplemental: dict[str, dict[int, pl.DataFrame]],
            manifest_ids: list[str],
            metrics: list[str],
            started_at: datetime,
    ) -> tuple[list[AggregateEvidence], list[ToolExecutionRecord]]:
        """League ranks for the selected metrics and the schedule faced, in both windows."""
        evidence: list[AggregateEvidence] = []
        executions: list[ToolExecutionRecord] = []
        target = _team(request.subject.id if request.subject else request.scope.team) or ""
        leagues = {"baseline": self._league_teams(request, request.scope.baseline, supplemental),
                   "comparison": self._league_teams(request, request.scope.comparison, supplemental)}

        def ranking(teams: dict[str, pl.DataFrame], metric: str) -> dict[str, Any] | None:
            values = {team: value for team, frame in teams.items() if (value := _metric(frame, metric, "team")) is not None}
            if target not in values:
                return None
            higher = METRICS[metric][5] is not False
            # Equal measurements share a competition rank, independent of group order.
            rank = 1 + sum(value > values[target] if higher else value < values[target] for value in values.values())
            return {"rank": rank, "teams": len(values), "value": values[target], "league_average": statistics.mean(values.values()),
                    "percentile": round(100 * (len(values) - rank) / max(1, len(values) - 1), 1)}

        for metric in [name for name in metrics if not name.startswith("lineup_")][:4]:
            current, previous = ranking(leagues["comparison"], metric), ranking(leagues["baseline"], metric)
            if current is None:
                continue
            benchmark_params = {"metric": metric, "season": request.scope.comparison.season, "rank": current["rank"],
                                "teams": current["teams"], "scope": active_league().league_scope}
            benchmark_id = stable_id("execution", {"tool": "benchmark_against_league", **benchmark_params})
            evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", benchmark_params),
                    metric=f"{metric}_league_rank",
                    label=f"League rank: {METRICS[metric][0]}",
                    value=current["rank"],
                    comparison_value=current["value"],
                    unit=f"rank of {current['teams']}",
                    sample_size=current["teams"],
                    row_set_sha256=_sha(benchmark_params),
                    dataset_manifest_ids=manifest_ids,
                    tool_execution_id=benchmark_id,
                    context={
                        "rank": current["rank"],
                        "teams": current["teams"],
                        "percentile": current["percentile"],
                        "league_average": round(current["league_average"], 6),
                        "distance_from_league_average": round(current["value"] - current["league_average"], 6),
                        **({"baseline_rank": previous["rank"], "baseline_teams": previous["teams"],
                            "baseline_percentile": previous["percentile"],
                            "baseline_league_average": round(previous["league_average"], 6)} if previous else {}),
                    },
                )
            )
            executions.append(
                ToolExecutionRecord(
                    execution_id=benchmark_id,
                    tool="benchmark_against_league",
                    parameters=benchmark_params,
                    started_at=started_at,
                    duration_ms=0,
                    result_sha256=_sha(benchmark_params),
                    dataset_manifest_ids=manifest_ids,
                )
            )
        opponent_col = next((column for column in ("opponent_team_abbreviation", "opponent_abbreviation") if column in comparison.columns),
                            None)
        if opponent_col is None or not leagues["comparison"]:
            return evidence, executions
        context_metric = "defensive_rating" if request.analysis_domain in {"offense", "shooting", "playmaking"} else "offensive_rating"
        faced_by_window: dict[str, dict[str, Any]] = {}
        for name, window in (("baseline", request.scope.baseline), ("comparison", request.scope.comparison)):
            subject_frame = comparison if name == "comparison" else self._window_frame(
                request, window.season, _window_segment(window), supplemental)
            if opponent_col not in subject_frame.columns:
                continue
            opponents = [team for value in subject_frame.get_column(opponent_col).drop_nulls().to_list()
                         if (team := _team(value))]
            strength = {team: value for team, frame in leagues[name].items() if (value := _metric(frame, context_metric, "team")) is not None}
            faced = [strength[team] for team in opponents if team in strength]
            if faced:
                faced_by_window[name] = {"opponents": opponents, "weighted_opponent_average": statistics.mean(faced),
                                         "league_average": statistics.mean(strength.values())}
        if "comparison" not in faced_by_window:
            return evidence, executions
        after, before = faced_by_window["comparison"], faced_by_window.get("baseline")
        opponent_params = {"context_metric": context_metric, "opponents": after["opponents"],
                           "baseline_opponents": before["opponents"] if before else None}
        opponent_id = stable_id("execution", {"tool": "adjust_for_opponents", **opponent_params})
        relative = after["weighted_opponent_average"] - after["league_average"]
        evidence.append(
            AggregateEvidence(
                evidence_id=stable_id("evidence", opponent_params),
                metric="opponent_context",
                label=f"Opponent {METRICS[context_metric][0]}",
                value=round(relative, 4),
                baseline_value=round(before["weighted_opponent_average"] - before["league_average"], 4) if before else None,
                comparison_value=round(relative, 4),
                unit="points per 100 possessions versus league average",
                sample_size=len(after["opponents"]),
                row_set_sha256=_sha(opponent_params),
                dataset_manifest_ids=manifest_ids,
                tool_execution_id=opponent_id,
                context={
                    "opponents": after["opponents"],
                    "league_average": after["league_average"],
                    "weighted_opponent_average": after["weighted_opponent_average"],
                    **({"baseline_league_average": before["league_average"],
                        "baseline_weighted_opponent_average": before["weighted_opponent_average"],
                        "baseline_games": len(before["opponents"])} if before else {}),
                    "reading": ("Negative values mean the defenses faced allowed fewer points than average (tougher)."
                                if context_metric == "defensive_rating"
                                else "Positive values mean the offenses faced scored more than average (tougher)."),
                },
                caveats=["Descriptive schedule context for each window, not a causal opponent adjustment; "
                         "opponent ratings cover the same window and include their games against this team."],
            )
        )
        executions.append(
            ToolExecutionRecord(
                execution_id=opponent_id,
                tool="adjust_for_opponents",
                parameters=opponent_params,
                started_at=started_at,
                duration_ms=0,
                result_sha256=_sha(opponent_params),
                dataset_manifest_ids=manifest_ids,
            )
        )
        adjusted = {}
        for name, window in (("baseline", request.scope.baseline), ("comparison", request.scope.comparison)):
            subject_frame = comparison if name == "comparison" else self._window_frame(
                request, window.season, _window_segment(window), supplemental)
            adjusted[name] = _opponent_adjusted_ratings(subject_frame, leagues[name], opponent_col) if leagues[name] else None
        if adjusted["baseline"] and adjusted["comparison"]:
            before, after = adjusted["baseline"], adjusted["comparison"]
            adjustment_params = {"method": "leave-one-game-out", "team": target, "games": [before["games"], after["games"]],
                                 "windows": [request.scope.baseline.model_dump(), request.scope.comparison.model_dump()]}
            adjustment_id = stable_id("execution", {"tool": "adjust_for_opponents", **adjustment_params})
            labels = {"opponent_adjusted_offensive_rating": ("Opponent-adjusted offensive rating (estimate)", "raw_offensive_rating"),
                      "opponent_adjusted_defensive_rating": ("Opponent-adjusted defensive rating (estimate)", "raw_defensive_rating"),
                      "opponent_adjusted_net_rating": ("Opponent-adjusted net rating (estimate)", None)}
            adjusted_evidence = []
            for metric, (label, raw) in labels.items():
                payload = {**adjustment_params, "metric": metric, "baseline": before[metric], "comparison": after[metric]}
                adjusted_evidence.append(AggregateEvidence(
                    evidence_id=stable_id("evidence", payload), metric=metric, label=label,
                    value=round(after[metric] - before[metric], 6), baseline_value=round(before[metric], 6),
                    comparison_value=round(after[metric], 6), unit="points per 100 possessions", sample_size=after["games"],
                    row_set_sha256=_sha(payload), dataset_manifest_ids=manifest_ids, tool_execution_id=adjustment_id,
                    context={"method": "leave-one-game-out", "estimate": True,
                             "baseline_games": before["games"], "comparison_games": after["games"],
                             "baseline_possessions": before["possessions"], "comparison_possessions": after["possessions"],
                             **({"baseline_unadjusted": round(before[raw], 6), "comparison_unadjusted": round(after[raw], 6)}
                                if raw else {})},
                    caveats=["Estimate: each game's rating is shifted by how far the opponent's rating, measured without that "
                             "game, sits from the league average, weighted by possessions. One pass, no iteration; opponents' "
                             "ratings still include their other games against this team."]))
            evidence.extend(adjusted_evidence)
            executions.append(ToolExecutionRecord(
                execution_id=adjustment_id, tool="adjust_for_opponents", parameters=adjustment_params, started_at=started_at,
                duration_ms=0, result_sha256=_sha([item.model_dump(mode="json") for item in adjusted_evidence]),
                dataset_manifest_ids=manifest_ids))
        return evidence, executions

    def _situational_split_analysis(
            self,
            request: AnalysisRequest,
            baseline: pl.DataFrame,
            comparison: pl.DataFrame,
            datasets: dict[int, pl.DataFrame],
            supplemental: dict[str, dict[int, pl.DataFrame]],
            manifests: list[DatasetManifest],
            metric: str,
            splits: list[str],
    ) -> tuple[list[AggregateEvidence], ToolExecutionRecord]:
        """Venue, opponent and rest from box scores; period, score state and clutch from play-by-play shots."""
        subject = request.subject
        subject_type = subject.type if subject else "team"
        side = "defense" if subject_type == "team" and request.analysis_domain == "defense" else "offense"
        game_splits = [split for split in splits if split in GAME_SPLITS]
        play_splits = [split for split in splits if split in PLAY_SPLITS]
        prepared = []
        for window, frame in ((request.scope.baseline, baseline), (request.scope.comparison, comparison)):
            schedule_source = supplemental.get("team_boxscores", {}).get(window.season)
            if schedule_source is None or schedule_source.is_empty():
                schedule_source = supplemental.get("player_boxscores", {}).get(window.season, pl.DataFrame())
            games = attach_game_splits(frame, franchise_rows(schedule_source)) if game_splits else frame
            shots = pl.DataFrame()
            if play_splits and "game_id" in frame.columns:
                # The subject's qualifying games for this window, so player DNPs and other segments stay out.
                game_ids = {str(value) for value in frame.get_column("game_id").drop_nulls().unique().to_list()}
                shots = shot_attempts(datasets.get(window.season, pl.DataFrame()), game_ids, subject_type, str(subject.id), side)
            prepared.append((games, shots))
        return situational_splits(
            metric=metric, metric_label=METRICS[metric][0], unit=_metric_unit(metric), splits=splits, subject_type=subject_type,
            baseline_games=prepared[0][0], comparison_games=prepared[1][0],
            baseline_shots=prepared[0][1], comparison_shots=prepared[1][1],
            measure=lambda frame: _metric(frame, metric, subject_type),
            manifest_ids=[item.manifest_id for item in manifests],
            parameters={"subject": subject.model_dump() if subject else None, "side": side,
                        "windows": [request.scope.baseline.model_dump(), request.scope.comparison.model_dump()]},
        )

    @staticmethod
    def _stats_shot_profile(request: AnalysisRequest, window: Any, supplemental: dict[str, dict[int, pl.DataFrame]]
                            ) -> dict[str, dict[str, float]] | None:
        """Zone profile from NBA Stats shots, only when they cover every one of the team's games in the window."""
        subject = request.subject
        season = window.season
        shots = supplemental.get("stats_shots", {}).get(season, pl.DataFrame())
        stats_schedule = supplemental.get("stats_schedules", {}).get(season, pl.DataFrame())
        team = _team(subject.id if subject.type == "team" else subject.team_id)
        if shots.is_empty() or stats_schedule.is_empty() or team is None:
            return None
        segment = _effective_segment(_window_segment(window), request.scope.season_type)
        stats_ids = segment_game_ids(stats_schedule, season, segment)
        espn_ids = segment_game_ids(supplemental.get("schedules", {}).get(season, pl.DataFrame()), season, segment)
        team_box = filter_team(supplemental.get("team_boxscores", {}).get(season, pl.DataFrame()), team)
        if not stats_ids or not espn_ids or "game_id" not in team_box.columns:
            return None
        expected = len({str(value) for value in team_box["game_id"].to_list()} & espn_ids)
        player = None
        if subject.type == "player":
            crosswalk = supplemental.get("player_crosswalk", {}).get(season, pl.DataFrame())
            if not {"espn_athlete_id", "nba_player_id"} <= set(crosswalk.columns):
                return None
            matches = crosswalk.filter(pl.col("espn_athlete_id").cast(pl.String) == identifier(subject.id))["nba_player_id"]
            matches = {identifier(value) for value in matches.drop_nulls().to_list()}
            if len(matches) != 1:
                return None
            player = matches.pop()
        team_shots = stats_shot_attempts(shots, stats_ids, team)
        if not expected or team_shots.is_empty() or team_shots["game_id"].n_unique() != expected:
            return None
        return zone_profile(stats_shot_attempts(shots, stats_ids, team, player) if player else team_shots)

    def _shot_profile_analysis(
            self,
            request: AnalysisRequest,
            datasets: dict[int, pl.DataFrame],
            supplemental: dict[str, dict[int, pl.DataFrame]],
            manifests: list[DatasetManifest],
    ) -> tuple[list[AggregateEvidence], list[ToolExecutionRecord], list[ChartArtifact]]:
        """Shot mix by zone on field-goal attempts only (free throws excluded); players count only their own shots."""
        subject = request.subject
        if subject is None:
            return [], [], []

        def profile(window: Any) -> dict[str, dict[str, float]]:
            games = self._window_frame(request, window.season, _window_segment(window), supplemental)
            game_ids = ({str(value) for value in games.get_column("game_id").drop_nulls().unique().to_list()}
                        if "game_id" in games.columns else set())
            if not game_ids:
                return zone_profile(pl.DataFrame())
            return zone_profile(shot_attempts(datasets.get(window.season, pl.DataFrame()), game_ids, subject.type, str(subject.id)))

        windows = (request.scope.baseline, request.scope.comparison)
        official = [self._stats_shot_profile(request, window, supplemental) for window in windows]
        # One source for both windows keeps the zones comparable.
        source = "nba_stats_shots" if all(item is not None for item in official) else "play_by_play"
        before, after = official if source == "nba_stats_shots" else (profile(windows[0]), profile(windows[1]))
        total_before = sum(item["attempts"] for item in before.values())
        total_after = sum(item["attempts"] for item in after.values())
        if not total_before or not total_after:
            return [], [], []
        manifest_ids = [item.manifest_id for item in manifests]
        zones = [zone for zone in after if before[zone]["attempts"] or after[zone]["attempts"]]
        params = {"subject": subject.model_dump(), "zones": zones, "free_throws": "excluded", "source": source,
                  "distance": "NBA Stats recorded shot distance" if source == "nba_stats_shots"
                  else "described or coordinate distance from play-by-play",
                  "shooter": "athlete_id_1" if subject.type == "player" else "team_abbreviation"}
        execution_id = stable_id("execution", {"tool": "compare_shot_profiles", **params})
        evidence, rows = [], []
        for zone in zones:
            before_share, after_share = before[zone]["attempts"] / total_before, after[zone]["attempts"] / total_after
            payload = {**params, "zone": zone, "baseline_share": before_share, "comparison_share": after_share}
            evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", payload),
                    metric="shot_zone_share",
                    label=f"{zone} attempt share",
                    value=round(after_share - before_share, 4),
                    baseline_value=round(before_share, 4),
                    comparison_value=round(after_share, 4),
                    unit="rate",
                    sample_size=round(after[zone]["attempts"]),
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=manifest_ids,
                    tool_execution_id=execution_id,
                    context={"zone": zone, "baseline_attempts": round(before[zone]["attempts"]),
                             "comparison_attempts": round(after[zone]["attempts"]),
                             "baseline_makes": before[zone]["makes"], "comparison_makes": after[zone]["makes"]},
                )
            )
            rows.extend(
                [{"zone": zone, "window": "Baseline", "share": before_share}, {"zone": zone, "window": "Comparison", "share": after_share}]
            )
        execution = ToolExecutionRecord(
            execution_id=execution_id,
            tool="compare_shot_profiles",
            parameters=params,
            started_at=datetime.now(UTC),
            duration_ms=0,
            result_sha256=_sha(rows),
            dataset_manifest_ids=manifest_ids,
        )
        chart = ChartArtifact(
            chart_id=stable_id("chart", {**params, "view": "shot-profile"}),
            title="Shot profile by zone",
            specification={
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "data": {"values": rows},
                "mark": "bar",
                "encoding": {
                    "x": {"field": "zone", "type": "nominal", "sort": zones},
                    "y": {"field": "share", "type": "quantitative", "axis": {"format": ".0%"}, "title": "Share of field-goal attempts"},
                    "xOffset": {"field": "window"},
                    "color": {"field": "window", "type": "nominal"},
                    "tooltip": [
                        {"field": "zone", "type": "nominal"},
                        {"field": "window", "type": "nominal"},
                        {"field": "share", "type": "quantitative", "format": ".1%"},
                    ],
                },
            },
            evidence_ids=[item.evidence_id for item in evidence],
        )
        accounting, accounting_execution, accounting_chart = shot_mix_accounting(before, after, subject.model_dump(), manifest_ids)
        return ([*evidence, *accounting], [execution, *([accounting_execution] if accounting_execution else [])],
                [chart, *([accounting_chart] if accounting_chart else [])])

    def _lineup_windows(
            self,
            request: AnalysisRequest,
            datasets: dict[int, pl.DataFrame],
            supplemental: dict[str, dict[int, pl.DataFrame]],
            windows: list[tuple[int, str]],
            source: str | None = None,
    ) -> tuple[list[pl.DataFrame], dict[str, Any]]:
        """Lineup frames for every window from ONE source, so windows stay comparable.

        The published NBA Stats aggregate is used when it covers every window's segment and subject;
        otherwise (date segments, ESPN player ids, or no package) units are rebuilt from play-by-play.
        """
        subject = request.subject
        packages = supplemental.get("lineups", {})
        if source in (None, "nba_stats_lineups"):
            frames = []
            for season, segment in windows:
                try:
                    frame = self._scope_lineups(packages[season], subject, request.scope.season_type, segment) if season in packages else None
                except ValueError:
                    frame = None
                frames.append(frame if frame is not None and not frame.is_empty() else None)
            if all(frame is not None for frame in frames):
                return frames, {"source": "nba_stats_lineups"}
            if source == "nba_stats_lineups":
                raise ValueError("the NBA Stats lineup package does not cover this window")
        frames, coverage = [], {"games": 0, "periods": 0, "resolved_periods": 0}
        for season, segment in windows:
            frame, window_coverage = self._rebuilt_lineups(request, season, segment, datasets, supplemental)
            if frame.is_empty():
                raise ValueError(
                    "lineup metrics need the NBA Stats lineup package for these segments, or play-by-play plus player box scores "
                    "with starters so five-player units can be rebuilt; neither produced a lineup for this window")
            frames.append(frame)
            for key in coverage:
                coverage[key] += window_coverage.get(key, 0)
        coverage["resolved_share"] = round(coverage["resolved_periods"] / coverage["periods"], 4) if coverage["periods"] else 0.0
        return frames, {"source": "play_by_play_reconstruction_v1", "coverage": coverage, "resolved_share": coverage["resolved_share"]}

    @staticmethod
    def _rebuilt_lineups(
            request: AnalysisRequest,
            season: int,
            segment: str,
            datasets: dict[int, pl.DataFrame],
            supplemental: dict[str, dict[int, pl.DataFrame]],
    ) -> tuple[pl.DataFrame, dict[str, Any]]:
        subject = request.subject
        player_box = supplemental.get("player_boxscores", {}).get(season, pl.DataFrame())
        pbp = datasets.get(season, pl.DataFrame())
        if pbp.is_empty() or player_box.is_empty():
            return pl.DataFrame(), {}
        team = _team(subject.id if subject.type == "team" else subject.team_id)
        if team is None and subject.type == "player":
            id_column = "player_id" if "player_id" in player_box.columns else "athlete_id"
            teams = canonical_column(player_box.filter(pl.col(id_column).cast(pl.String) == identifier(subject.id)), "team_abbreviation",
                                     "_team")["_team"].drop_nulls().unique().to_list()
            team = teams[0] if len(teams) == 1 else None
        if team is None:
            return pl.DataFrame(), {}
        schedule = supplemental.get("schedules", {}).get(season, pl.DataFrame())
        game_ids = segment_game_ids(schedule, season, _effective_segment(segment, request.scope.season_type))
        team_games = filter_team(canonical_column(player_box, "team_abbreviation", "_team"), team, ("_team",))
        ids = {str(value) for value in team_games["game_id"].unique().to_list()}
        ids = ids & game_ids if game_ids else ids if segment == "full_season" else set()
        frame, coverage = reconstruct_lineups(pbp, player_box, ids)
        if frame.is_empty():
            return frame, coverage
        frame = frame.filter(pl.col("team_abbreviation") == team)
        if subject.type == "player":
            frame = frame.filter(pl.col("group_id").str.split("-").list.contains(identifier(subject.id)))
        return frame, coverage

    @staticmethod
    def _scope_lineups(
            frame: pl.DataFrame,
            subject: Any,
            season_type: str = "ALL",
            segment: str = "full_season",
    ) -> pl.DataFrame:
        """Canonicalize the published aggregate lineup table before measuring it.

        SportsDataverse may include the same unit once for every measure type and
        per-mode. Ratings belong to the advanced table and must be counted once.
        Aggregate releases can support regular season/playoffs, but not arbitrary
        date-bounded segments; those require possession-level lineup data.
        """
        scoped = frame
        segment = _effective_segment(segment, season_type)
        if segment not in {"full_season", "regular_season", "playoffs"}:
            raise ValueError(
                f"the aggregate lineup package cannot validate the {segment.replace('_', ' ')} segment; "
                "sync possession-level lineup data or choose regular season/playoffs"
            )
        if subject.type == "team":
            scoped = filter_team(scoped, subject.id, ("team_abbreviation",) if "team_abbreviation" in scoped.columns else ("team_id",))
        else:
            token = str(subject.id)
            if "group_id" in scoped.columns:
                scoped = scoped.filter(pl.col("group_id").cast(pl.String).str.contains(token, literal=True))
            elif "group_name" in scoped.columns:
                scoped = scoped.filter(pl.col("group_name").cast(pl.String).str.contains(token, literal=True))
        if "group_set" in scoped.columns:
            values = {str(value).casefold() for value in scoped.get_column("group_set").drop_nulls().unique().to_list()}
            if "lineups" in values:
                scoped = scoped.filter(pl.col("group_set").cast(pl.String).str.to_lowercase() == "lineups")
        if "measure_type" in scoped.columns:
            values = {str(value).casefold() for value in scoped.get_column("measure_type").drop_nulls().unique().to_list()}
            if "advanced" in values:
                scoped = scoped.filter(pl.col("measure_type").cast(pl.String).str.to_lowercase() == "advanced")
        if "season_type" in scoped.columns and segment != "full_season":
            normalized = pl.col("season_type").cast(pl.String).str.to_lowercase().str.replace_all(r"[ _]", "-")
            accepted = ["2", "reg", "regular", "regular-season"] if segment == "regular_season" else ["3", "post", "postseason", "playoffs"]
            scoped = scoped.filter(normalized.is_in(accepted))
        if "per_mode" in scoped.columns:
            modes = {str(value).casefold() for value in scoped.get_column("per_mode").drop_nulls().unique().to_list()}
            preferred = next((mode for mode in ("totals", "pergame", "per-game") if mode in modes), None)
            if preferred:
                scoped = scoped.filter(pl.col("per_mode").cast(pl.String).str.to_lowercase() == preferred)
        keys = [column for column in ("team_abbreviation", "team_id", "group_id", "season_type") if column in scoped.columns]
        if keys:
            scoped = unique_records(scoped, keys, "NBA lineup aggregate")
        return scoped

    @staticmethod
    def _subject_role(row: dict[str, Any], subject: Any) -> str:
        """How the player subject took part: the primary actor, or a credited assist, steal, block or foul drawn."""
        target = identifier(subject.id)
        if identifier(row.get("athlete_id_1")) == target:
            return "primary"
        description = str(row.get("description") or row.get("text") or "")
        for index in (2, 3):
            if identifier(row.get(f"athlete_id_{index}")) == target:
                return _related_player_role(description, str(row.get(f"athlete_name_{index}") or "") or None) or "involved"
        return "involved"

    @staticmethod
    def _possession_teams(row: dict[str, Any]) -> tuple[str, str]:
        """Recorded team codes for the offense and defense of the possession the event belongs to.

        ESPN credits a defensive rebound or a defensive foul to the defending team, so for those events
        the recorded team is the defense; every other event's team is the offense.
        """
        event = str(row.get("team_abbreviation") or "")
        home, away = str(row.get("home_team_abbrev") or ""), str(row.get("away_team_abbrev") or "")
        event_team = _team(event)
        other = away if event_team and event_team == _team(home) else home if event_team == _team(away) else ""
        kind = f"{row.get('type_text') or ''} {row.get('description') or row.get('text') or ''}".casefold()
        if not event:
            return "", ""
        if "defensive rebound" in kind or ("foul" in kind and "offensive" not in kind and "technical" not in kind):
            return other, event
        return event, other

    @staticmethod
    def _representative_plays(
            request: AnalysisRequest,
            frame: pl.DataFrame,
            supplemental: dict[str, dict[int, pl.DataFrame]],
            manifest: DatasetManifest,
            baseline_frame: pl.DataFrame | None = None,
            baseline_manifest: DatasetManifest | None = None,
            metric_label: str | None = None,
            execution_id: str | None = None,
    ) -> list[PlayEvidence]:
        subject = request.subject
        if subject is None or frame.is_empty():
            return []
        sources = [("comparison", request.scope.comparison, frame, manifest)]
        if baseline_frame is not None and baseline_manifest is not None:
            sources.insert(0, ("baseline", request.scope.baseline, baseline_frame, baseline_manifest))
        candidates: list[EvidenceCandidate] = []
        # A team's defensive evidence is the opponent's possessions in its games, scored from the defense's side.
        defensive = subject.type == "team" and request.analysis_domain == "defense"
        subject_team = _team(subject.id if subject.type == "team" else subject.team_id)
        for window_name, window, source_frame, source_manifest in sources:
            schedule = supplemental.get("schedules", {}).get(window.season, pl.DataFrame())
            segment = _effective_segment(_window_segment(window), request.scope.season_type)
            game_ids = segment_game_ids(schedule, window.season, segment)
            scoped = (
                source_frame.filter(pl.col("game_id").cast(pl.String).is_in(game_ids))
                if game_ids and "game_id" in source_frame.columns
                else source_frame
            )
            if "type_text" in scoped.columns:
                # Substitutions, timeouts and period markers are bookkeeping, not possessions.
                scoped = scoped.filter(~pl.col("type_text").cast(pl.String).fill_null("").str.contains(ADMIN_EVENTS))
            if subject.type == "team":
                team = subject_team or str(subject.id).upper()
                scoped = canonical_column(canonical_column(scoped, "home_team_abbrev", "_home"), "away_team_abbrev", "_away")
                in_game = (pl.col("_home") == team) | (pl.col("_away") == team)
                if "team_abbreviation" in scoped.columns:
                    scoped = canonical_column(scoped, "team_abbreviation", "_event_team")
                    owner = pl.col("_event_team")
                    if request.analysis_domain != "rebounding":
                        # Offense and defense evidence follow the possession: a defensive rebound or a defensive
                        # foul is recorded for the defending team but belongs to the opponent's possession.
                        recorded_kind = pl.col("type_text").cast(pl.String).fill_null("") if "type_text" in scoped.columns else pl.lit("")
                        text_column = "description" if "description" in scoped.columns else "text"
                        kind = pl.concat_str(recorded_kind, pl.lit(" "), pl.col(text_column).cast(pl.String).fill_null("")).str.to_lowercase()
                        defending = kind.str.contains("defensive rebound") | (
                            kind.str.contains("foul") & ~kind.str.contains("offensive") & ~kind.str.contains("technical"))
                        other = pl.when(pl.col("_event_team") == pl.col("_home")).then(pl.col("_away")).otherwise(pl.col("_home"))
                        owner = pl.when(defending).then(other).otherwise(pl.col("_event_team"))
                    scoped = scoped.filter(in_game & owner.is_not_null() & (owner != team) if defensive else owner == team)
                else:
                    scoped = scoped.filter(in_game)
            else:
                columns = [column for column in ("athlete_id_1", "athlete_id_2", "athlete_id_3", "player_id") if column in scoped.columns]
                if columns:
                    target = identifier(subject.id)
                    scoped = scoped.filter(pl.any_horizontal(
                        pl.col(column).cast(pl.String).str.replace(r"\.0$", "") == target for column in columns))
            for row in scoped.iter_rows(named=True):
                description = str(row.get("description") or row.get("text") or "").lower()
                score_value = float(row.get("score_value") or 0)
                shot_value = float(_shot_value(description, row) or score_value or 2)
                made = "make" in description or score_value > 0
                missed = "miss" in description or " blocks " in description
                role = NBAPlugin._subject_role(row, subject) if subject.type == "player" else "primary"
                if defensive:
                    outcome = -score_value if score_value else 2.0 if "turnover" in description else 1.0 if missed else 0.0
                elif role == "steal":
                    outcome = 2.0
                elif role == "block":
                    outcome = shot_value
                elif role == "assist":
                    outcome = shot_value if made else 1.0
                elif role == "foul drawn":
                    outcome = 1.0
                elif role != "primary":
                    outcome = 0.0
                elif request.analysis_domain in {"scoring", "shooting"}:
                    outcome = shot_value if made else -shot_value if missed else 0.0
                elif request.analysis_domain == "playmaking":
                    outcome = 2.0 if "assist" in description else -2.0 if "turnover" in description else score_value * 0.25
                elif request.analysis_domain == "rebounding":
                    outcome = 1.0 if "rebound" in description else 0.0
                elif request.analysis_domain == "defense":
                    # Player defense: a defensive board ends the opponent's possession; a personal foul helps the opponent.
                    outcome = (1.0 if "defensive rebound" in f"{str(row.get('type_text') or '').lower()} {description}"
                               else -1.0 if "foul" in description and "offensive" not in description else 0.0)
                elif request.analysis_domain == "turnovers":
                    outcome = -2.0 if "turnover" in description else score_value * 0.25
                else:
                    outcome = score_value if score_value else -1.0 if missed or "turnover" in description else 0.0
                recorded_type = str(row.get("type_text") or row.get("type_abbreviation") or "").strip().lower()
                event_type = role if role not in {"primary", "involved"} else recorded_type
                if not event_type:
                    event_type = next(
                        (token for token in ("turnover", "rebound", "assist", "miss", "make", "foul") if token in description), "event"
                    )
                event_team = str(row.get("team_abbreviation") or subject.team_id or subject.id).upper()
                home, away = str(row.get("home_team_abbrev") or "").upper(), str(row.get("away_team_abbrev") or "").upper()
                reference = subject_team or _team(event_team)
                opponent = away if reference and _team(home) == reference else home
                context_fields = ("period", "clock", "home_score", "away_score", "description")
                context_quality = sum(row.get(name) is not None for name in context_fields) / len(context_fields)
                candidates.append(
                    EvidenceCandidate(
                        key=f"{source_manifest.season}:{row.get('game_id')}:{row.get('play_id')}",
                        window=window_name,
                        game_id=str(row.get("game_id")),
                        event_type=event_type,
                        payload=(row, source_manifest),
                        outcome_value=outcome,
                        relevance=abs(outcome) + (1.0 if request.analysis_domain.replace("ing", "") in description else 0.0),
                        context_quality=context_quality,
                        opponent=opponent,
                        period=str(row.get("period") or ""),
                    )
                )
        selected = select_diverse_evidence(candidates, metric_label=metric_label, per_window=4)
        directories: dict[int, tuple[dict[str, tuple[str, str]], list[str]]] = {}
        evidence = []
        for selection in selected:
            row, source_manifest = selection.candidate.payload
            evidence.append(NBAPlugin._event_evidence(
                row, source_manifest, supplemental, directories,
                evidence_id=stable_id("play", {"season": source_manifest.season, "game": str(row.get("game_id")),
                                               "play": int(float(row.get("play_id") or 0)), "subject": subject.id}),
                team_fallback=str(subject.team_id or subject.id),
                metric_value=selection.candidate.outcome_value,
                supporting=selection.role != "counterexample",
                window=selection.candidate.window,
                evidence_role=selection.role,
                selection_reason=selection.reason,
                selection_metric=selection.selection_metric,
                candidate_pool_size=selection.candidate_pool_size,
                selector_version=selection.selector_version,
                tool_execution_id=execution_id,
            ))
        return evidence

    def game_events(self, frame: pl.DataFrame, manifest: DatasetManifest,
                    supplemental: dict[str, dict[int, pl.DataFrame]]) -> list[PlayEvidence]:
        """Every recorded event of one game as browsing context, with the same visualization fields as evidence.

        Nothing here is selected as report evidence: no role, window or evidence value is assigned.
        """
        directories: dict[int, tuple[dict[str, tuple[str, str]], list[str]]] = {}
        events = []
        for row in frame.iter_rows(named=True):
            play_id = int(float(row.get("play_id") or 0))
            events.append(NBAPlugin._event_evidence(
                row, manifest, supplemental, directories,
                evidence_id=stable_id("game-event", {"season": manifest.season, "game": str(row.get("game_id")), "play": play_id}),
                team_fallback=str(row.get("home_team_abbrev") or ""), supporting=False))
        return events

    @staticmethod
    def _event_evidence(
            row: dict[str, Any],
            source_manifest: DatasetManifest,
            supplemental: dict[str, dict[int, pl.DataFrame]],
            directories: dict[int, tuple[dict[str, tuple[str, str]], list[str]]],
            *,
            evidence_id: str,
            team_fallback: str,
            **selection: Any,
    ) -> PlayEvidence:
        """One recorded play-by-play row as evidence with recorded context only; nothing missing is inferred."""
        season = source_manifest.season
        lineup_frame = supplemental.get("lineups_v3", {}).get(season, pl.DataFrame())
        possession_frame = supplemental.get("possessions_v3", {}).get(season, pl.DataFrame())
        play_id = int(float(row.get("play_id") or 0))
        description = str(row.get("description") or row.get("text") or "NBA play")
        game_id = str(row.get("game_id"))
        period = int(row.get("period") or 0) or None
        possession_number = None
        offense_players: list[str] = []
        defense_players: list[str] = []
        source_packages = ["play_by_play"]
        possession_team, defending_team = NBAPlugin._possession_teams(row)
        if not possession_frame.is_empty() and {
            "game_id",
            "start_order_index",
            "end_order_index",
        } <= set(possession_frame.columns):
            possession = possession_frame.filter(
                (pl.col("game_id").cast(pl.String) == game_id)
                & (_numeric(possession_frame, "start_order_index") <= play_id)
                & (_numeric(possession_frame, "end_order_index") >= play_id)
            )
            if period is not None and "period" in possession.columns:
                possession = possession.filter(_numeric(possession, "period") == period)
            possession = possession.unique()
            if possession.height == 1:
                possession_row = possession.row(0, named=True)
                possession_number = possession_row.get("possession_number")
                offense_players = [
                    str(possession_row[column])
                    for column in (f"off_player_{index}" for index in range(1, 6))
                    if possession_row.get(column) is not None
                ]
                defense_players = [
                    str(possession_row[column])
                    for column in (f"def_player_{index}" for index in range(1, 6))
                    if possession_row.get(column) is not None
                ]
                source_packages.append("possessions_v3")
        if not offense_players and not lineup_frame.is_empty() and "game_id" in lineup_frame.columns:
            lineup = lineup_frame.filter(pl.col("game_id").cast(pl.String) == game_id)
            if period is not None and "period" in lineup.columns:
                lineup = lineup.filter(_numeric(lineup, "period") == period)
            action_column = "action_number" if "action_number" in lineup.columns else "play_id" if "play_id" in lineup.columns else None
            if action_column:
                lineup = lineup.with_columns(_numeric(lineup, action_column).alias("_action_order"))
                lineup = lineup.filter(pl.col("_action_order") <= play_id)
                # Select the latest recorded action, never the last received row.
                lineup = lineup.filter(pl.col("_action_order") == pl.col("_action_order").max()).unique()
            else:
                lineup = lineup.head(0)
            if lineup.height == 1:
                lineup_row = lineup.row(0, named=True)
                home_players = [
                    str(lineup_row[column])
                    for column in (f"home_player_{index}" for index in range(1, 6))
                    if lineup_row.get(column) is not None
                ]
                away_players = [
                    str(lineup_row[column])
                    for column in (f"away_player_{index}" for index in range(1, 6))
                    if lineup_row.get(column) is not None
                ]
                if _team(possession_team) == _team(row.get("away_team_abbrev")):
                    offense_players, defense_players = away_players, home_players
                else:
                    offense_players, defense_players = home_players, away_players
                source_packages.append("lineups_v3")
        scoring_play = _recorded_boolean(row.get("scoring_play"))
        shooting_play = _recorded_boolean(row.get("shooting_play"))
        shot_result = _shot_result(description, scoring_play, shooting_play)
        shot_point = _shot_point(row) if shooting_play or shot_result else None
        shot_distance = _shot_distance(description, row, shot_point) if shooting_play or shot_result else None
        # Names resolve only recorded on-court ids, so build the directory only when a play has them.
        if (offense_players or defense_players) and season not in directories:
            directories[season] = _player_directory(supplemental, season)
        directory, directory_packages = directories.get(season, ({}, []))
        offense_names: list[str] = []
        offense_positions: list[str] = []
        defense_names: list[str] = []
        defense_positions: list[str] = []
        if directory and any(player in directory for player in (*offense_players, *defense_players)):
            offense_names = [directory.get(player, (player, ""))[0] for player in offense_players]
            offense_positions = [directory.get(player, ("", ""))[1] for player in offense_players]
            defense_names = [directory.get(player, (player, ""))[0] for player in defense_players]
            defense_positions = [directory.get(player, ("", ""))[1] for player in defense_players]
            source_packages.extend(name for name in directory_packages if name not in source_packages)
        secondary_player = str(row.get("athlete_name_2") or "") or None
        tertiary_player = str(row.get("athlete_name_3") or "") or None
        sport = active_rules().league
        return PlayEvidence(
            evidence_id=evidence_id,
            sport=sport,
            season=season,
            game_id=game_id,
            play_id=play_id,
            team=str(row.get("team_abbreviation") or team_fallback),
            description=description,
            dataset_manifest_id=source_manifest.manifest_id,
            **selection,
            visualization=PlayVisualization(
                sport=sport,
                source_packages=source_packages,
                period=period,
                quarter=period,
                clock=str(row.get("clock") or "") or None,
                event_type=str(row.get("type_text") or row.get("type_abbreviation") or "") or None,
                player_id=str(row.get("athlete_id_1") or "") or None,
                player_name=str(row.get("athlete_name_1") or "") or None,
                team_id=str(row.get("team_id") or "") or None,
                team_abbreviation=str(row.get("team_abbreviation") or "") or None,
                home_team_abbreviation=str(row.get("home_team_abbrev") or "") or None,
                away_team_abbreviation=str(row.get("away_team_abbrev") or "") or None,
                home_score=_maybe_int(row.get("home_score")),
                away_score=_maybe_int(row.get("away_score")),
                possession_team=possession_team or None,
                defensive_team=defending_team or None,
                scoring_play=scoring_play,
                shooting_play=shooting_play,
                shot_result=shot_result,
                shot_value=_shot_value(description, row) if shooting_play or shot_result else None,
                shot_distance=shot_distance,
                shot_x=shot_point[0] if shot_point else None,
                shot_y=shot_point[1] if shot_point else None,
                shot_coordinate_system="court_feet" if shot_point else None,
                possession_number=int(possession_number) if possession_number is not None else None,
                offense_player_ids=offense_players,
                defense_player_ids=defense_players,
                offense_names=offense_names,
                offense_positions=offense_positions,
                defense_names=defense_names,
                defense_positions=defense_positions,
                game_date=str(row.get("game_date") or "") or None,
                home_team_name=str(row.get("home_team_name") or "") or None,
                away_team_name=str(row.get("away_team_name") or "") or None,
                quarter_seconds_remaining=_maybe_float(row.get("start_quarter_seconds_remaining")),
                game_seconds_remaining=_maybe_float(row.get("start_game_seconds_remaining")),
                secondary_player_name=secondary_player,
                secondary_player_role=_related_player_role(description, secondary_player),
                tertiary_player_name=tertiary_player,
                tertiary_player_role=_related_player_role(description, tertiary_player),
            ),
        )
