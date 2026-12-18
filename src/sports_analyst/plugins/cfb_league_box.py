"""Division and conference ranks for college football box-score metrics, from the national league-tier files.

The national schedule (dates, weeks, scores, division and conference) and ESPN team box scores cover every FBS game, so
a team's points, yards, conversions and turnovers can be ranked without downloading any other school. Ranks use the
app's own metric definitions and are emitted as ``league_rank_*``, ``league_percentile_*``, ``conference_rank_*`` and
``league_average_delta_*`` rows beside the team's measured value.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

import polars as pl

from sports_analyst.models import AggregateEvidence, stable_id
from sports_analyst.plugins.cfb_league import _summary, _window_rows

PROVIDER = "SportsDataverse national college-football schedule and ESPN team box-score files"
MINIMUM_GAMES = 3
MINIMUM_ATTEMPTS = 40
# app metric: side, numerator column, denominator column, higher is better
BOX_METRICS = {
    "win_rate": ("offense", "win", "games", True),
    "points_per_game": ("offense", "points", "games", True),
    "points_allowed_per_game": ("defense", "points", "games", False),
    "total_yards_per_game": ("offense", "yards", "games", True),
    "yards_allowed_per_game": ("defense", "yards", "games", False),
    "passing_yards_per_game": ("offense", "pass_yards", "games", True),
    "passing_yards_allowed_per_game": ("defense", "pass_yards", "games", False),
    "net_yards_per_pass_attempt": ("offense", "pass_yards", "pass_attempts", True),
    "net_yards_per_pass_allowed": ("defense", "pass_yards", "pass_attempts", False),
    "rushing_yards_per_game": ("offense", "rush_yards", "games", True),
    "rushing_yards_allowed_per_game": ("defense", "rush_yards", "games", False),
    "yards_per_rush": ("offense", "rush_yards", "rush_attempts", True),
    "yards_per_rush_allowed": ("defense", "rush_yards", "rush_attempts", False),
    "third_down_rate": ("offense", "third_conversions", "third_attempts", True),
    "opponent_third_down_rate": ("defense", "third_conversions", "third_attempts", False),
    "fourth_down_rate": ("offense", "fourth_conversions", "fourth_attempts", True),
    "turnovers_per_game": ("offense", "turnovers", "games", False),
    "takeaways_per_game": ("defense", "turnovers", "games", True),
}
BENCHMARKS = (("league_rank", "FBS rank", "rank (1 is best)"), ("league_percentile", "FBS percentile", "percentile"),
              ("conference_rank", "conference rank", "rank (1 is best)"), ("league_average_delta", "distance from FBS average", None))


def _number(column: str) -> pl.Expr:
    return pl.col(column).cast(pl.String).str.strip_chars().cast(pl.Float64, strict=False)


def _pair(column: str, separator: str, index: int) -> pl.Expr:
    return pl.col(column).cast(pl.String).str.split(separator).list.get(index, null_on_oob=True).cast(pl.Float64, strict=False)


def team_game_table(schedule: pl.DataFrame, box: pl.DataFrame) -> pl.DataFrame:
    """One row per team per completed game: that team's offense and the opponent it faced."""
    games = schedule.select(
        pl.col("game_id").cast(pl.String), "week", "season_type",
        pl.col("start_date").cast(pl.String).str.slice(0, 10).alias("date"),
        *[pl.col(f"{side}_{field}").cast(pl.String).alias(f"{side}_{field}") for side in ("home", "away")
          for field in ("id", "division", "conference")],
        *[pl.col(f"{side}_points").cast(pl.Float64).alias(f"{side}_points") for side in ("home", "away")])
    stats = box.select(
        pl.col("game_id").cast(pl.String), pl.col("team_id").cast(pl.String).alias("offense_id"),
        _number("totalYards").alias("yards"), _number("netPassingYards").alias("pass_yards"),
        _number("rushingYards").alias("rush_yards"), _number("rushingAttempts").alias("rush_attempts"),
        _pair("completionAttempts", "/", 1).alias("pass_attempts"), _number("turnovers").alias("turnovers"),
        _pair("thirdDownEff", "-", 0).alias("third_conversions"), _pair("thirdDownEff", "-", 1).alias("third_attempts"),
        _pair("fourthDownEff", "-", 0).alias("fourth_conversions"), _pair("fourthDownEff", "-", 1).alias("fourth_attempts"))
    joined = stats.join(games, on="game_id", how="inner").filter(
        pl.col("home_points").is_not_null() & pl.col("away_points").is_not_null())
    home = pl.col("offense_id") == pl.col("home_id")

    def side(home_value: str, away_value: str) -> pl.Expr:
        return pl.when(home).then(pl.col(home_value)).otherwise(pl.col(away_value))

    return joined.filter(home | (pl.col("offense_id") == pl.col("away_id"))).select(
        "game_id", "week", "season_type", "date", "offense_id",
        side("away_id", "home_id").alias("defense_id"),
        side("home_division", "away_division").alias("offense_division"),
        side("away_division", "home_division").alias("defense_division"),
        side("home_conference", "away_conference").alias("offense_conference"),
        side("away_conference", "home_conference").alias("defense_conference"),
        side("home_points", "away_points").alias("points"),
        (side("home_points", "away_points") > side("away_points", "home_points")).cast(pl.Float64).alias("win"),
        pl.lit(1.0).alias("games"), "yards", "pass_yards", "pass_attempts", "rush_yards", "rush_attempts", "turnovers",
        "third_conversions", "third_attempts", "fourth_conversions", "fourth_attempts")


def box_league_evidence(tables: dict[int, pl.DataFrame], windows: dict[str, Any], season_type: str, week_ranges: bool,
                        team: str, measured: list[AggregateEvidence], manifest_ids: list[str], execution_id: str,
                        ) -> list[AggregateEvidence]:
    """FBS and conference benchmarks for each measured team metric that the national files can reproduce."""
    evidence = []
    for item in measured:
        if item.metric not in BOX_METRICS:
            continue
        side, total, denominator, higher = BOX_METRICS[item.metric]
        minimum = MINIMUM_GAMES if denominator == "games" else MINIMUM_ATTEMPTS
        summaries = {}
        for name in ("baseline", "comparison"):
            window = windows[name]
            table = tables.get(window.season)
            rows = _window_rows(table, window, season_type, week_ranges) if table is not None else None
            # ESPN's national box scores cover FBS games fully but only some FCS games, so only FBS teams are ranked.
            summary = _summary(rows, team, side, total, higher, denominator, minimum) if rows is not None else None
            summaries[name] = summary if summary and summary["division"] == "fbs" else None
        if not all(summaries.values()):
            continue
        before, after = summaries["baseline"], summaries["comparison"]
        conference_ok = all(entry["conference"] and entry["conference_teams"] >= 4 for entry in (before, after))
        caveat = (f"Ranked among {before['teams']} (baseline) and {after['teams']} (comparison) FBS teams with at least "
                  f"{minimum} {'games' if denominator == 'games' else 'attempts'} in the national files"
                  + (f"; conference: {after['conference']} ({after['conference_teams']} teams)" if conference_ok else "")
                  + ". Values are recomputed from the national files and can differ slightly from the school's own "
                    "game-by-game figures. Not opponent-adjusted.")
        for kind, text, unit in BENCHMARKS:
            if kind == "conference_rank" and not conference_ok:
                continue  # Independents and tiny conferences get no conference rank.
            payload = {"tool": "benchmark_against_league", "source": "cfb_national_box", "metric": item.metric, "kind": kind,
                       "team": team, "windows": {key: window.model_dump(mode="json") for key, window in windows.items()},
                       "baseline": before[kind], "comparison": after[kind]}
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=f"{kind}_{item.metric}", label=f"{item.label} {text}",
                value=round(after[kind] - before[kind], 4), baseline_value=round(before[kind], 4),
                comparison_value=round(after[kind], 4), unit=unit or item.unit, sample_size=after["plays"],
                row_set_sha256=hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest(),
                dataset_manifest_ids=manifest_ids, tool_execution_id=execution_id, caveats=[caveat],
                context={"benchmark": "fbs_division", "league_teams": after["teams"], "baseline_league_teams": before["teams"],
                         "conference": after["conference"], "conference_teams": after["conference_teams"],
                         "provider": PROVIDER, "base_metric": item.metric}))
    return evidence
