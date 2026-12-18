"""Schedule-adjusted context for college football: each game against what that opponent usually does.

For every game in a window the team's figure is compared with the opponent's average in its OTHER recorded games
of the same season (games against the selected team are excluded). Points come from the opponents' ESPN team
schedules, one cached request per opponent and season type. Yardage needs the opponent's own box scores, so it is
used only when that opponent's team package is already installed. This is schedule context, not an opponent-adjusted
rating: it does not model opponent talent, home field, pace or the order games were played.
"""
from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from typing import Any

import polars as pl

from sports_analyst.models import AggregateEvidence, MetricDefinition, stable_id

logger = logging.getLogger("sports_analyst.cfb")

# metric: label, unit, higher_is_better, subject field, opponent field (both per game)
SCHEDULE_ADJUSTED = {
    "schedule_adjusted_points_for": (
        "Points scored above opponents' usual points allowed", "points per game", True, "points_for", "points_against"),
    "schedule_adjusted_points_allowed": (
        "Points allowed above opponents' usual points scored", "points per game", False, "points_against", "points_for"),
    "schedule_adjusted_total_yards": (
        "Total yards above opponents' usual yards allowed", "yards per game", True, "total_yards", "yards_allowed"),
    "schedule_adjusted_yards_allowed": (
        "Yards allowed above opponents' usual total yards", "yards per game", False, "yards_allowed", "total_yards"),
}
MINIMUM_OTHER_GAMES = 2
MINIMUM_CONTEXT_GAMES = 2
OPPONENT_GAME_COLUMNS = ["opponent_id", "game_id", "points_for", "points_against", "total_yards", "yards_allowed"]


def definition(metric: str) -> MetricDefinition:
    label, unit, higher, subject_field, opponent_field = SCHEDULE_ADJUSTED[metric]
    return MetricDefinition(
        value=metric, label=label, category="schedule context",
        description=(f"Mean, over the team's games, of its {subject_field.replace('_', ' ')} in the game minus the opponent's "
                     f"average {opponent_field.replace('_', ' ')} in its other recorded games that season, in {unit}."),
        formula=f"mean_g({subject_field}_g - mean(opponent {opponent_field} in its other games))",
        qualifying_plays=(f"Completed games whose opponent has at least {MINIMUM_OTHER_GAMES} other completed games recorded "
                          "that season; games against the selected team are excluded from the opponent's average."),
        interpretation=("Positive means the team scored (or gained, or allowed) more than its opponents usually allow (or "
                        "score). It is schedule context for the raw figures, not an opponent-adjusted rating."),
        higher_is_better=higher,
        limitations=[
            "Opponent averages are retrospective: they include games played after the matchup.",
            "Not adjusted for home field, pace, garbage time, FBS/FCS level or the opponent's own schedule.",
            "Yardage versions use only opponents whose own team package is installed; points use every opponent schedule.",
        ],
    )


def _side(row: dict[str, Any], team: str) -> tuple[str, str] | None:
    if str(row.get("home_team_id")) == team:
        return "home", "away"
    if str(row.get("away_team_id")) == team:
        return "away", "home"
    return None


def collect_opponent_games(schedule: pl.DataFrame, team: str, season: int, fetch_schedule: Callable[[str, int], dict],
                           installed_stats: Callable[[str, int], pl.DataFrame | None] | None = None,
                           progress: Callable[[str], None] | None = None) -> pl.DataFrame:
    """Every opponent's other completed games this season, with points and (when installed) yardage."""
    opponents = set()
    for row in schedule.to_dicts():
        if (sides := _side(row, team)) and row.get(f"{sides[1]}_team_id"):
            opponents.add(str(row[f"{sides[1]}_team_id"]))
    rows = []
    for index, opponent in enumerate(sorted(opponents)):
        if progress:
            progress(f"Checking opponents' other games · {season} · {index + 1} of {len(opponents)}")
        try:
            games = fetch_schedule(opponent, season)
        except Exception as error:  # A missing opponent schedule leaves that opponent without context, never zero.
            logger.warning("cfb_opponent_schedule_unavailable opponent=%s season=%s error_type=%s",
                           opponent, season, type(error).__name__)
            continue
        yards = {}
        stats = installed_stats(opponent, season) if installed_stats else None
        if stats is not None and {"game_id", "team_id", "total_yards", "opp_total_yards"} <= set(stats.columns):
            for item in stats.filter(pl.col("team_id").cast(pl.String) == opponent).to_dicts():
                yards[str(item["game_id"])] = (item.get("total_yards"), item.get("opp_total_yards"))
        for game in games.values():
            sides = _side(game, opponent)
            if not game.get("completed") or sides is None:
                continue
            own, other = sides
            if str(game.get(f"{other}_team_id")) == team:
                continue
            scored, allowed = game.get(f"{own}_score"), game.get(f"{other}_score")
            if scored is None or allowed is None:
                continue
            gained, conceded = yards.get(str(game["game_id"]), (None, None))
            rows.append({"opponent_id": opponent, "game_id": str(game["game_id"]), "points_for": float(scored),
                         "points_against": float(allowed),
                         "total_yards": float(gained) if gained is not None else None,
                         "yards_allowed": float(conceded) if conceded is not None else None})
    return pl.DataFrame(rows, schema={"opponent_id": pl.String, "game_id": pl.String, "points_for": pl.Float64,
                                      "points_against": pl.Float64, "total_yards": pl.Float64, "yards_allowed": pl.Float64})


def _window_value(metric: str, schedule: pl.DataFrame, opponent_games: pl.DataFrame, team_stats: pl.DataFrame,
                  team: str) -> dict[str, Any] | None:
    _label, _unit, _higher, subject_field, opponent_field = SCHEDULE_ADJUSTED[metric]
    yards = {}
    if {"game_id", "team_id", "total_yards", "opp_total_yards"} <= set(team_stats.columns):
        for item in team_stats.filter(pl.col("team_id").cast(pl.String) == team).to_dicts():
            yards[str(item["game_id"])] = {"total_yards": item.get("total_yards"), "yards_allowed": item.get("opp_total_yards")}
    differences, other_games, opponents = [], [], set()
    for row in schedule.to_dicts():
        sides = _side(row, team)
        if sides is None:
            continue
        own, other = sides
        opponent = str(row.get(f"{other}_team_id"))
        if subject_field in {"points_for", "points_against"}:
            scored, allowed = row.get(f"{own}_score"), row.get(f"{other}_score")
            value = scored if subject_field == "points_for" else allowed
        else:
            value = yards.get(str(row["game_id"]), {}).get(subject_field)
        if value is None or opponent_games.is_empty():
            continue
        history = opponent_games.filter((pl.col("opponent_id") == opponent) & (pl.col("game_id") != str(row["game_id"])))
        history = history.drop_nulls(opponent_field)
        if history.height < MINIMUM_OTHER_GAMES:
            continue
        differences.append(float(value) - float(history[opponent_field].mean()))
        other_games.append(history.height)
        opponents.add(opponent)
    if len(differences) < MINIMUM_CONTEXT_GAMES:
        return None
    return {"value": sum(differences) / len(differences), "games": len(differences), "eligible": schedule.height,
            "opponents": len(opponents), "median_other_games": sorted(other_games)[len(other_games) // 2]}


def schedule_adjusted_evidence(schedules: dict[str, pl.DataFrame], seasons: dict[str, int],
                               opponent_games: dict[int, pl.DataFrame], team_stats: dict[int, pl.DataFrame],
                               team: str, manifest_ids: list[str], execution_id: str,
                               analysis_domain: str) -> list[AggregateEvidence]:
    """Baseline-versus-comparison evidence for each schedule-adjusted metric with enough context in both windows."""
    wanted = list(SCHEDULE_ADJUSTED)
    if analysis_domain == "defense":
        wanted = ["schedule_adjusted_points_allowed", "schedule_adjusted_yards_allowed", *wanted[:1], wanted[2]]
    evidence = []
    for metric in wanted:
        summaries = {}
        for name in ("baseline", "comparison"):
            season = seasons[name]
            summaries[name] = _window_value(metric, schedules[name], opponent_games.get(season, pl.DataFrame()),
                                            team_stats.get(season, pl.DataFrame()), team)
        if not all(summaries.values()):
            continue
        before, after = summaries["baseline"], summaries["comparison"]
        label, unit, _higher, _subject, _opponent = SCHEDULE_ADJUSTED[metric]
        payload = {"tool": "schedule_adjusted_context", "metric": metric, "team": team, "seasons": seasons,
                   "baseline": before, "comparison": after}
        evidence.append(AggregateEvidence(
            evidence_id=stable_id("evidence", payload), metric=metric, label=label,
            value=round(after["value"] - before["value"], 4), baseline_value=round(before["value"], 4),
            comparison_value=round(after["value"], 4), unit=unit, sample_size=after["games"],
            row_set_sha256=hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest(),
            dataset_manifest_ids=manifest_ids, tool_execution_id=execution_id,
            caveats=[
                f"Schedule context, not an opponent-adjusted rating: baseline {before['games']}/{before['eligible']} and "
                f"comparison {after['games']}/{after['eligible']} games had an opponent with at least {MINIMUM_OTHER_GAMES} "
                f"other recorded games (median {before['median_other_games']} and {after['median_other_games']}).",
                "Opponent averages come from ESPN team schedules (points) or the opponent's installed box scores (yards) "
                "and include games played after the matchup.",
            ],
            context={"benchmark": "opponents_other_games", "analytical_role": "supporting_signal",
                     "baseline_games": before["games"], "comparison_games": after["games"],
                     "baseline_opponents": before["opponents"], "comparison_opponents": after["opponents"],
                     "reading": "Positive = more than the opponents usually allow (offense) or score (defense)."},
        ))
    return evidence
