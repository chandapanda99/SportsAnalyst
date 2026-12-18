"""National and conference context for college football from the CFBD-derived SportsDataverse season file.

The season file (one checksum-verified parquet per season, every game) is reduced once to per-team, per-game
totals and cached beside it. Ranks are computed among teams of the subject's own division (FBS or FCS) and its
conference over the same window. Values carry the provider's own EPA/success model and are kept under their own
cfbd_* metric names: they are never mixed with, or substituted for, the app's ESPN-derived modeled values.
"""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import polars as pl

from sports_analyst.models import AggregateEvidence, MetricDefinition, stable_id

logger = logging.getLogger("sports_analyst.cfb")

PROVIDER = "SportsDataverse cfbfastR season play-by-play (CFBD-derived)"
TABLE_VERSION = "1"
# metric: label, side, total column, higher_is_better
LEAGUE_METRICS = {
    "cfbd_epa_per_play": ("EPA/play (CFBD model)", "offense", "epa", True),
    "cfbd_success_rate": ("Success rate (CFBD model)", "offense", "success", True),
    "cfbd_explosive_rate": ("Explosive play rate (CFBD play data)", "offense", "explosive", True),
    "cfbd_epa_per_play_allowed": ("EPA/play allowed (CFBD model)", "defense", "epa", False),
    "cfbd_success_rate_allowed": ("Success rate allowed (CFBD model)", "defense", "success", False),
    "cfbd_explosive_rate_allowed": ("Explosive play rate allowed (CFBD play data)", "defense", "explosive", False),
}
BENCHMARKS = (
    ("league_rank", "division rank", "rank (1 is best)"),
    ("league_percentile", "division percentile", "percentile"),
    ("conference_rank", "conference rank", "rank (1 is best)"),
    ("league_average_delta", "distance from division average", None),
)
MINIMUM_PLAYS = 100


def definition(metric: str) -> MetricDefinition:
    label, side, total, higher = LEAGUE_METRICS[metric]
    meaning = {"epa": "mean provider EPA", "success": "share of provider-defined successful plays",
               "explosive": "share of rushes gaining 10+ yards and passes gaining 20+ yards"}[total]
    return MetricDefinition(
        value=metric, label=label, category=f"league context ({side})",
        description=f"{meaning} on {'the team' if side == 'offense' else 'opponents'}' rush and pass plays, from {PROVIDER}.",
        formula=f"sum({total}) / scrimmage plays, by {'offense' if side == 'offense' else 'defense'} team",
        qualifying_plays="Rush and pass plays (sacks count as passes) with a provider EPA value, in the selected window.",
        interpretation="Ranks compare the team with its own division and conference over the same window.",
        higher_is_better=higher,
        limitations=["Provider model values, not the app's ESPN-derived EPA; never compare the two scales directly.",
                     "Not opponent-adjusted; includes garbage time.",
                     f"Teams with fewer than {MINIMUM_PLAYS} qualifying plays in the window are left out of the ranking."],
    )


def team_game_table(path: Path) -> pl.DataFrame:
    """Per-game, per-team offensive totals, reduced once from the season file and cached beside it."""
    cached = Path(path).with_name(f"team_games_v{TABLE_VERSION}.parquet")
    if cached.exists():
        return pl.read_parquet(cached)
    plays = (pl.scan_parquet(path)
             .filter(((pl.col("rush") == 1) | (pl.col("pass") == 1)) & pl.col("EPA").is_not_null()))
    home = pl.col("pos_team") == pl.col("home")
    away = pl.col("pos_team") == pl.col("away")

    def pick(home_column: str, away_column: str, offense: bool) -> pl.Expr:
        first, second = (home_column, away_column) if offense else (away_column, home_column)
        return pl.when(home).then(pl.col(first)).when(away).then(pl.col(second)).otherwise(None)

    table = (plays.with_columns(
                offense_id=pick("home_team_id", "away_team_id", True).cast(pl.String),
                defense_id=pick("home_team_id", "away_team_id", False).cast(pl.String),
                offense_division=pick("home_team_division", "away_team_division", True),
                defense_division=pick("home_team_division", "away_team_division", False),
                offense_conference=pick("home_team_conference", "away_team_conference", True),
                defense_conference=pick("home_team_conference", "away_team_conference", False),
                explosive=(((pl.col("rush") == 1) & (pl.col("yards_gained") >= 10))
                           | ((pl.col("pass") == 1) & (pl.col("yards_gained") >= 20))).cast(pl.Float64),
                date=pl.col("start_date").cast(pl.String).str.slice(0, 10))
             .filter(pl.col("offense_id").is_not_null() & pl.col("defense_id").is_not_null())
             .group_by(["game_id", "week", "season_type", "date", "offense_id", "defense_id", "offense_division",
                        "defense_division", "offense_conference", "defense_conference"])
             .agg(plays=pl.len(), epa=pl.col("EPA").sum(), success=pl.col("success").fill_null(0).sum(),
                  explosive=pl.col("explosive").sum())
             .collect())
    table.write_parquet(cached)
    return table


def _window_rows(table: pl.DataFrame, window: Any, season_type: str, week_ranges: bool) -> pl.DataFrame:
    rows = table
    if season_type in {"REG", "POST"}:
        rows = rows.filter(pl.col("season_type") == ("regular" if season_type == "REG" else "postseason"))
    if week_ranges and getattr(window, "weeks", None):
        rows = rows.filter(pl.col("week").is_between(*window.weeks))
    if getattr(window, "start_date", None):
        rows = rows.filter(pl.col("date") >= window.start_date)
    if getattr(window, "end_date", None):
        rows = rows.filter(pl.col("date") <= window.end_date)
    return rows


def _summary(rows: pl.DataFrame, team: str, side: str, total: str, higher: bool, denominator: str = "plays",
             minimum: int = MINIMUM_PLAYS) -> dict[str, Any] | None:
    """Rank ``total / denominator`` among teams of the subject's division (and conference) with ``minimum`` or more."""
    key, division_column, conference_column = (("offense_id", "offense_division", "offense_conference") if side == "offense"
                                               else ("defense_id", "defense_division", "defense_conference"))
    mine = rows.filter(pl.col(key) == team)
    if mine.is_empty():
        return None
    division = mine[division_column].drop_nulls().mode().sort()[0] if mine[division_column].drop_nulls().len() else None
    conference = mine[conference_column].drop_nulls().mode().sort()[0] if mine[conference_column].drop_nulls().len() else None
    if division is None:
        return None
    # Each team's own division and its most frequent conference label in the window.
    teams = (rows.group_by(key).agg(plays=pl.col(denominator).sum(), total=pl.col(total).sum(),
                                    division=pl.col(division_column).mode().first(),
                                    conference=pl.col(conference_column).mode().first())
             .filter((pl.col("division") == division) & (pl.col("plays") >= minimum) & (pl.col("plays") > 0))
             .with_columns(rate=pl.col("total") / pl.col("plays")))
    values = dict(zip(teams[key].to_list(), teams["rate"].to_list(), strict=True))
    if team not in values or len(values) < 10:
        return None
    target = values[team]
    peers = {item: value for item, value, label in zip(teams[key].to_list(), teams["rate"].to_list(),
                                                      teams["conference"].to_list(), strict=True) if label == conference}

    def rank(population: dict[str, float]) -> int:
        return 1 + sum((value > target) if higher else (value < target) for value in population.values())

    return {"value": target, "plays": int(teams.filter(pl.col(key) == team)["plays"][0]),
            "league_rank": rank(values), "conference_rank": rank(peers),
            "league_percentile": 100 * sum((value <= target) if higher else (value >= target) for value in values.values())
                                 / len(values),
            "league_average_delta": target - sum(values.values()) / len(values),
            "teams": len(values), "conference_teams": len(peers), "division": division, "conference": conference}


def league_evidence(tables: dict[int, pl.DataFrame], windows: dict[str, Any], season_type: str, week_ranges: bool,
                    team: str, analysis_domain: str, manifest_ids: list[str], execution_id: str,
                    ) -> list[AggregateEvidence]:
    """Provider values and division/conference benchmarks for the subject in both windows."""
    sides = {"defense": ["defense"], "defender": ["defense"]}.get(
        analysis_domain, ["offense"] if analysis_domain in {"offense", "passing", "rushing", "receiving", "quarterback"}
        else ["offense", "defense"])
    metrics = [metric for metric, item in LEAGUE_METRICS.items() if item[1] in sides]
    if len(sides) == 2:
        metrics = ["cfbd_epa_per_play", "cfbd_epa_per_play_allowed"]
    evidence = []
    for metric in metrics:
        label, side, total, higher = LEAGUE_METRICS[metric]
        summaries = {}
        for name, window in windows.items():
            table = tables.get(window.season)
            summaries[name] = (_summary(_window_rows(table, window, season_type, week_ranges), team, side, total, higher)
                               if table is not None else None)
        if not all(summaries.values()):
            continue
        before, after = summaries["baseline"], summaries["comparison"]
        source = {season: tables[season]["source_asset_sha256"][0] for season in sorted({window.season for window in windows.values()})
                  if "source_asset_sha256" in tables[season].columns and tables[season].height}
        caveat = (f"{PROVIDER}; provider model values kept separate from the app's own EPA. Ranked among "
                  f"{before['teams']} (baseline) and {after['teams']} (comparison) {str(after['division']).upper()} teams with "
                  f"at least {MINIMUM_PLAYS} qualifying plays; conference: {after['conference']} ({after['conference_teams']} "
                  "teams). Not opponent-adjusted.")
        # Independents and tiny conferences get no conference rank.
        conference_ok = all(item["conference"] and item["conference_teams"] >= 4 for item in (before, after))
        rows = [(metric, label, "value", None)] + [(f"{kind}_{metric}", f"{label} {text}", kind, unit) for kind, text, unit in BENCHMARKS
                                                   if kind != "conference_rank" or conference_ok]
        for name, row_label, field, unit in rows:
            payload = {"tool": "cfbd_league_context", "metric": name, "team": team, "source": source,
                       "windows": {key: window.model_dump(mode="json") for key, window in windows.items()},
                       "baseline": before[field], "comparison": after[field]}
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=name, label=row_label,
                value=round(after[field] - before[field], 6), baseline_value=round(before[field], 6),
                comparison_value=round(after[field], 6),
                unit=unit or ("EPA per play" if total == "epa" else "rate"), sample_size=after["plays"],
                row_set_sha256=hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest(),
                dataset_manifest_ids=manifest_ids, tool_execution_id=execution_id, caveats=[caveat],
                context={"benchmark": f"{after['division']}_division", "league_teams": after["teams"],
                         "conference": after["conference"], "conference_teams": after["conference_teams"],
                         "provider": PROVIDER, "validation": "provider_model_values", "baseline_plays": before["plays"],
                         "source_assets": source}))
    return evidence
