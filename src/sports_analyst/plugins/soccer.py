"""Evidence-bound comparisons for ESPN soccer match snapshots."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

import polars as pl

from sports_analyst.analysis.ordering import unique_records
from sports_analyst.datasets.soccer.catalog import SOCCER_COMPETITIONS, SOCCER_DATASETS, soccer_season_label
from sports_analyst.datasets.soccer.expected_goals import PLAYER_XG_FIELDS, TEAM_XG_FIELDS, numeric
from sports_analyst.datasets.soccer.season_statistics import FIELDS as SEASON_STAT_FIELDS
from sports_analyst.datasets.soccer.statistics import EVENT_METRICS, MATCH_METRICS, event_value, measured_value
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
    TeamOption,
    ToolDefinition,
    ToolExecutionRecord,
    stable_id,
)
from sports_analyst.presentation.charts import metric_row_comparison_spec


@dataclass
class SoccerAnalysisResult:
    aggregate_evidence: list[AggregateEvidence]
    play_evidence: list[PlayEvidence]
    charts: list[ChartArtifact]
    executions: list[ToolExecutionRecord]
    caveats: list[str]


# label, source dataset, subject, domain, unit, explanation
METRICS = {
    "points_per_match": ("Points per match", "play_by_play", "team", "results", "points", "Average league points: three for a win, one for a draw."),
    "win_rate": ("Win rate", "play_by_play", "team", "results", "rate", "Share of completed matches won."),
    "draw_rate": ("Draw rate", "play_by_play", "team", "results", "rate", "Share of completed matches drawn."),
    "loss_rate": ("Loss rate", "play_by_play", "team", "results", "rate", "Share of completed matches lost."),
    "goals_for_per_match": ("Goals for per match", "play_by_play", "team", "results", "goals", "Goals scored per completed match."),
    "goals_against_per_match": ("Goals against per match", "play_by_play", "team", "defense", "goals", "Goals conceded per completed match."),
    "shots_per_match": ("Shots per match", "team_stats", "team", "attack", "shots", "Average shots per match."),
    "shots_on_target_per_match": ("Shots on target per match", "team_stats", "team", "attack", "shots", "Average shots on target per match."),
    "possession_pct": ("Possession", "team_stats", "team", "control", "percentage", "Average share of possession in each match."),
    "xg_per_match": ("Expected goals per match", "expected_goals", "team", "attack", "goals", "Expected goals (xG) rate each shot by how often shots like it are scored. This is the team's average per match."),
    "xga_per_match": ("Expected goals against per match", "expected_goals", "team", "defense", "goals", "Expected goals (xG) rate each shot by how often shots like it are scored. This is the average allowed to opponents per match."),
    "xg_difference_per_match": ("Expected goal difference per match", "expected_goals", "team", "results", "goals", "Expected goals created minus expected goals allowed, per match."),
    "non_penalty_xg_per_match": ("Non-penalty xG per match", "expected_goals", "team", "attack", "goals", "Average expected goals per match, leaving out penalties."),
    "goals_minus_xg_per_match": ("Goals minus xG per match", "expected_goals", "team", "attack", "goals", "Goals scored minus expected goals, per match. Above zero means the team scored more than its chances suggest."),
    "appearances": ("Appearances", "lineups", "player", "usage", "matches", "Matches the player started or came on in as a substitute. Matches spent entirely on the bench do not count."),
    "starts": ("Starts", "lineups", "player", "usage", "matches", "Matches the player started."),
    "goals": ("Goals", "key_events", "player", "scoring", "goals", "Goals the player scored."),
    "assists": ("Assists", "lineups", "player", "scoring", "assists", "Assists credited to the player."),
    "cards": ("Cards", "key_events", "player", "discipline", "cards", "Yellow and red cards shown to the player."),
    "expected_goals": ("Expected goals", "player_expected_goals", "player", "scoring", "goals", "Expected goals (xG) rate each shot by how often shots like it are scored. This is the player's total."),
    "non_penalty_expected_goals": ("Non-penalty expected goals", "player_expected_goals", "player", "scoring", "goals", "The player's total expected goals, leaving out penalties."),
    "goals_minus_xg": ("Goals minus xG", "player_expected_goals", "player", "scoring", "goals", "Goals minus expected goals. Above zero means the player scored more than their chances suggest."),
}
PROVIDER_NAMES = {"match_analytics": "FotMob", "asa_analytics": "American Soccer Analysis", "understat_team_matches": "Understat"}
SPECIAL_DESCRIPTIONS = {
    "expected_goals": "Expected goals (xG) per match: how many goals an average team would score from the same shots.",
    "expected_goals_on_target": "Expected goals on target per match: like xG, but also counting where each shot was heading.",
    "expected_assists": "Expected assists per match: how likely the team's passes were to become assists.",
    "non_penalty_xg": "Expected goals (xG) per match, leaving out penalties.",
    "asa_team_xgoals": "Expected goals (xG) per match, from the source's team model.",
    "asa_player_xgoals": "Expected goals (xG) per match, adding up the source's player shot values.",
    "asa_expected_points": "Expected points per match: league points an average team would earn from the same chances.",
    "expected_points": "Expected points per match: league points an average team would earn from the same chances.",
    "ppda": "Passes the opponent makes for each defensive action. A lower number means more intense pressing.",
    "deep_completions": "Average passes completed close to the opponent's goal per match.",
}
for name, (label, source, domain, field, denominator, unit) in MATCH_METRICS.items():
    METRICS[name] = (label, source, "team", domain, unit,
        (f"{field.replace('_', ' ').capitalize()} divided by {denominator.replace('_', ' ')}." if denominator
         else SPECIAL_DESCRIPTIONS.get(field) or f"Average {label.split(' per ')[0].lower()} per match.")
        + (f" From {PROVIDER_NAMES[source]}, so it can differ from ESPN." if source in PROVIDER_NAMES else ""))
for name, (label, domain, field) in EVENT_METRICS.items():
    METRICS[name] = (label, "open_events", "team", domain, "goals" if field == "xg" else "model units",
        ("Average expected goals (xG) per match, adding up every recorded shot." if field == "xg"
         else "Average expected threat (xT) per match: how much passes and carries raised the chance of scoring.")
        + " Covers only the matches in StatsBomb's open data.")
SEASON_METRICS = {}
for subject_type in ("team", "player"):
    for field in SEASON_STAT_FIELDS:
        if subject_type == "team" and field == "minutes":
            continue
        name = f"season_{subject_type}_{field}"
        SEASON_METRICS[name] = field
        domain = ("scoring" if field in {"goals", "assists", "shots", "shots_on_target", "expected_goals", "non_penalty_expected_goals"} else "usage") if subject_type == "player" else (
            "defense" if field in {"tackles", "interceptions"} else "control" if "passes" in field else "attack")
        METRICS[name] = (f"Published season {field.replace('_', ' ')}", "season_statistics", subject_type, domain,
                         "minutes" if field == "minutes" else "goals" if "goals" in field else "count",
                         f"{field.replace('_', ' ').capitalize()} over the whole season, as published by ESPN. Works only when comparing full seasons.")

DOMAIN_DESCRIPTIONS = {
    "results": "Points, wins and goals per match.",
    "attack": "Goals, shots and expected goals created.",
    "defense": "Goals and expected goals conceded.",
    "control": "Share of possession.",
    "usage": "A player's appearances and starts.",
    "scoring": "A player's goals and expected goals.",
    "discipline": "A player's cards per appearance.",
}
DEFAULTS = {
    "results": ["points_per_match", "win_rate", "goals_for_per_match", "goals_against_per_match", "xg_difference_per_match"],
    "attack": ["goals_for_per_match", "shots_per_match", "shots_on_target_per_match", "xg_per_match", "non_penalty_xg_per_match", "goals_minus_xg_per_match"],
    "defense": ["goals_against_per_match", "xga_per_match"],
    "control": ["possession_pct"],
    "usage": ["appearances", "starts"],
    "scoring": ["goals", "appearances", "expected_goals", "non_penalty_expected_goals", "goals_minus_xg"],
    "discipline": ["cards", "appearances"],
}


def _sha(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def _number(value: Any) -> float | None:
    try:
        return float(str(value).replace("%", "").replace(",", "")) if value is not None else None
    except ValueError:
        return None


def _match_window(frame: pl.DataFrame, start: str | None, end: str | None) -> pl.DataFrame:
    if frame.is_empty() or "date" not in frame.columns:
        return frame
    dates = pl.col("date").cast(pl.String).str.slice(0, 10)
    if start:
        frame = frame.filter(dates >= start)
    if end:
        frame = frame.filter(dates <= end)
    return frame


HIGHER_IS_BETTER = {"points_per_match": True, "win_rate": True, "goals_for_per_match": True,
                    "goals_against_per_match": False, "loss_rate": False, "cards": False}
# Chance creation, chance quality and completed passing read higher-is-better; conceding chances and discipline
# lower-is-better. Defensive volume (tackles, clearances, saves), possession, PPDA, usage counts and goals minus xG
# describe style or circumstance, so they stay without a better direction.
_FIELD_DIRECTION = {
    "shots": True, "shots_on_target": True, "total_shots": True, "xg": True, "expected_goals": True,
    "non_penalty_xg": True, "non_penalty_expected_goals": True, "xg_difference": True, "expected_goals_on_target": True,
    "expected_assists": True, "big_chances": True, "chances_created": True, "touches_opp_box": True,
    "passes_into_final_third": True, "line_breaking_passes": True, "accurate_crosses": True, "accurate_long_balls": True,
    "accurate_passes": True, "pass_completion_rate": True, "corners": True, "deep_completions": True,
    "expected_points": True, "team_xgoals": True, "player_xgoals": True, "xt": True, "goals": True, "assists": True,
    "duels_won": True, "aerials_won": True, "tackles_won": True,
    "xga": False, "big_chances_missed": False, "fouls_committed": False, "yellow_cards": False, "red_cards": False,
    "offsides": False,
}
_NEUTRAL_FIELDS = {
    "draw_rate", "possession_pct", "goals_minus_xg", "appearances", "starts", "minutes", "passes", "total_passes", "tackles",
    "interceptions", "clearances", "defensive_shot_blocks", "recoveries", "saves", "ppda",
}


# Result metrics every club's match results record, so the whole competition can be ranked from installed data.
BENCHMARK_METRICS = ("points_per_match", "win_rate", "goals_for_per_match", "goals_against_per_match")


def _metric_field(metric: str) -> str:
    field = metric
    for prefix in ("season_team_", "season_player_", "fotmob_", "understat_", "asa_", "open_"):
        field = field.removeprefix(prefix)
    return field.removesuffix("_per_match")


for _metric in METRICS:
    if _metric not in HIGHER_IS_BETTER and (_direction := _FIELD_DIRECTION.get(_metric_field(_metric))) is not None:
        HIGHER_IS_BETTER[_metric] = _direction
    elif _metric not in HIGHER_IS_BETTER and _metric_field(_metric) in _NEUTRAL_FIELDS:
        HIGHER_IS_BETTER[_metric] = None  # Listed so that only an unclassified metric is logged.


def _appearances(games: set[str], lineups: pl.DataFrame, events: pl.DataFrame, subject_id: str) -> tuple[float | None, int]:
    """Count matches started or entered as a substitute, and the squad matches where that can be told.

    A lineup lists the whole squad. ESPN's substitution event names the incoming player as its athlete, so a listed
    non-starter played only if they have one. Without any recorded substitutions a match cannot settle that, and is left out.
    """
    if lineups.is_empty() or not {"game_id", "athlete_id", "starter"} <= set(lineups.columns):
        return None, 0
    substitutions: dict[str, set[str]] = {}
    if {"game_id", "athlete_id", "type"} <= set(events.columns):
        for item in events.select("game_id", "athlete_id", "type").iter_rows(named=True):
            if "substitution" in str(item["type"] or "").lower():
                substitutions.setdefault(str(item["game_id"]), set()).add(str(item["athlete_id"]))
    squad: dict[str, bool] = {}
    for item in lineups.filter(pl.col("athlete_id").cast(pl.String) == subject_id).iter_rows(named=True):
        game_id = str(item["game_id"])
        if game_id in games:
            squad[game_id] = squad.get(game_id, False) or item["starter"] is True
    played = {game_id for game_id, started in squad.items() if started or subject_id in substitutions.get(game_id, set())}
    settled = played | (squad.keys() & substitutions.keys())
    return (float(len(played)), len(settled)) if settled else (None, 0)


class SoccerPlugin:
    sport_id = "soccer"
    display_name = "Soccer"

    def tools(self) -> list[ToolDefinition]:
        return [ToolDefinition(name=name, description=description) for name, description in (
            ("compare_soccer_windows", "Compare team or player metrics across verified match windows."),
            ("find_representative_matches", "Show recorded matches and events supporting the comparison."),
            ("explain_metric", "Explain a soccer metric and its source limitations."),
        )]

    def analysis_options(self, manifests: list[DatasetManifest], context: Any = None) -> AnalysisOptions:
        context = context if isinstance(context, dict) else {}
        competition = context.get("competition") or "eng.1"
        from sports_analyst.datasets.soccer.understat import DATASETS as UNDERSTAT_DATASETS
        from sports_analyst.datasets.soccer.understat import LEAGUES as UNDERSTAT_LEAGUES
        if competition not in SOCCER_COMPETITIONS:
            raise ValueError(f"Unsupported soccer competition: {competition}")
        selected = [item for item in manifests if item.competition == competition]
        schedules = context.get("schedules", {})
        available = sorted({item.season for item in selected if item.dataset == "play_by_play"
                            and item.season in schedules and not schedules[item.season].is_empty()
                            and "status" in schedules[item.season].columns
                            and schedules[item.season].get_column("status").cast(pl.String).str.to_lowercase()
                            .is_in(["status_final", "status_full_time", "final"]).any()})
        team_names: dict[str, str] = {}
        for frame in schedules.values():
            for side in ("home", "away"):
                id_column, name_column = f"{side}_team_id", f"{side}_team"
                if {id_column, name_column} <= set(frame.columns):
                    for item in frame.select(id_column, name_column).drop_nulls().unique().iter_rows():
                        team_names[str(item[0])] = str(item[1])
        now = datetime.now(UTC)
        latest = now.year if SOCCER_COMPETITIONS[competition][1] or now.month < 7 else now.year + 1
        years = list(range(2016, latest + 1))

        def metric_seasons(name: str, source: str) -> list[int]:
            if name in SEASON_METRICS:
                field = SEASON_METRICS[name]
                if "expected_goals" in field:
                    return sorted({m.season for m in selected if m.season in available
                                   and m.dataset.startswith(f"season_statistics_{METRICS[name][2]}_")
                                   and (m.coverage.get(f"{field}_rows", 0) > 0 or (source == "team_stats" and field in m.columns))})
                return available
            if name in TEAM_XG_FIELDS:
                return sorted({m.season for m in selected if m.dataset == "expected_goals" and m.season in available
                               and m.coverage.get(f"{name}_rows", 0) > 0})
            if name in PLAYER_XG_FIELDS:
                field = PLAYER_XG_FIELDS[name][0]
                covered = {m.season for m in selected if m.dataset == "expected_goals"
                           and m.coverage.get(f"{field}_rows", 0) > 0}
                return sorted({m.season for m in selected if m.dataset == "lineups" and m.season in available and m.season in covered})
            if name in MATCH_METRICS:
                field = MATCH_METRICS[name][3]
                return sorted({m.season for m in selected if m.dataset == source and m.season in available
                               and (m.coverage.get(f"{field}_rows", 0) > 0 or (source == "team_stats" and field in m.columns))})
            seasons = {m.season for m in selected if m.dataset == source and m.season in available}
            if name == "appearances":
                # Substitutions, recorded with the match events, show who came off the bench.
                seasons &= {m.season for m in selected if m.dataset == "key_events"}
            return sorted(seasons)

        return AnalysisOptions(
            data_setup={"label": f"{SOCCER_COMPETITIONS[competition][0]} match data",
                        "description": "Download completed fixtures and available match detail before investigating.",
                        "required_datasets": ["play_by_play"],
                        "recommended_datasets": ["team_stats", "lineups", "key_events", "match_analytics"],
                        "descriptions": {"play_by_play": "Fixture scores and dates.", "team_stats": "Per-match team figures, including recorded ESPN xG, xG against and non-penalty xG where available.",
                                         "lineups": "Player appearances and starts.", "key_events": "Goals, cards, and match timeline.",
                                         "open_events": "Selected StatsBomb open-data matches: full events, spatial actions and versioned xT. Requires soccer-events extra; check source license. Coverage is not universal.",
                                         "match_players": "Native FotMob player-match counters, chance creation, defense and physical metrics. Player IDs are not ESPN identities.",
                                         "asa_analytics": "MLS/NWSL ASA team-model xG, player-shot-model xG and expected points. Availability must be verified.",
                                         "match_analytics": "FotMob match/player statistics, xG/xGOT, shots, formations and context where recorded. Separate source; strict fixture matching.",
                                         "understat_team_matches": "Understat team-match xG, non-penalty xG and recorded context. Separate provider model; five European leagues.",
                                         "understat_player_matches": "Native Understat player-match xG, xA, xGChain and xGBuildup. ESPN athlete crosswalk required.",
                                         "understat_shots": "Understat shot locations and recorded xG; event locations, not tracking. No inferred xGOT.",
                                         "whoscored_events": "WhoScored spatial event stream for static recaps; enabled by default. Five European domestic leagues; source access and match coverage vary.",
                                         "expected_goals": "Recorded match xG, xG against, and non-penalty xG. Coverage varies by season; player xG is fetched when requested."}},
            sport="soccer", teams=[TeamOption(value=key, label=value) for key, value in sorted(team_names.items(), key=lambda pair: pair[1])],
            available_seasons=available, syncable_seasons=list(reversed(years)),
            metrics=[MetricOption(value=name, label=info[0], category=info[3].title(), description=info[5],
                                  analysis_domain=info[3], available_seasons=metric_seasons(name, info[1]),
                                  subject_types=[info[2]]) for name, info in METRICS.items()],
            default_metrics=DEFAULTS["results"],
            analysis_domains=[{"value": key, "label": key.title(), "description": DOMAIN_DESCRIPTIONS[key],
                               "subject_type": "player" if key in {"usage", "scoring", "discipline"} else "team"}
                              for key in DEFAULTS],
            default_metrics_by_domain=DEFAULTS,
            split_dimensions=[],
            comparison_windows=[
                ComparisonWindowOption(value="full_seasons", label="Season range",
                                       description="Every season from the first through the last, each shown in the trend."),
                ComparisonWindowOption(value="date_ranges", label="Date ranges", description="Compare matches in two selected date ranges."),
                ComparisonWindowOption(value="head_to_head", label="Head-to-head",
                                       description="Compare two teams or two players over the same seasons in this competition."),
            ],
            week_values=[], syncable_datasets=[d for d in SOCCER_DATASETS
                if (d != "asa_analytics" or competition in {"usa.1", "usa.nwsl"})
                and (d not in UNDERSTAT_DATASETS or competition in UNDERSTAT_LEAGUES)
                and (d != "whoscored_events" or competition in UNDERSTAT_LEAGUES)],
            dataset_min_seasons={dataset: 2016 for dataset in SOCCER_DATASETS},
            dataset_available_seasons={dataset: years for dataset in SOCCER_DATASETS},
            subject_types=[{"value": "team", "label": "Team"}, {"value": "player", "label": "Player"}],
        )

    def resolve_players(self, query: str, sources: Iterable[tuple[int, pl.DataFrame]]) -> list[PlayerOption]:
        found: dict[str, dict] = {}
        needle = query.casefold().strip()
        for season, frame in sources:
            if not {"athlete_id", "athlete"} <= set(frame.columns):
                continue
            columns = [name for name in ("athlete_id", "athlete", "team_id", "position", "listed_position") if name in frame.columns]
            for row in frame.select(columns).drop_nulls(["athlete_id", "athlete"]).unique().iter_rows(named=True):
                player_id = str(row["athlete_id"])
                name = str(row["athlete"])
                if needle and needle not in name.casefold():
                    continue
                item = found.setdefault(player_id, {"name": name, "teams": set(), "positions": set(), "listed": set(), "seasons": set()})
                item["seasons"].add(season)
                if row.get("team_id"):
                    item["teams"].add(str(row["team_id"]))
                # Cached ESPN lineups label bench players "SUB"; that is not a position.
                if row.get("position") and str(row["position"]).strip().upper() != "SUB":
                    item["positions"].add(str(row["position"]))
                if row.get("listed_position"):
                    item["listed"].add(str(row["listed_position"]))
        # Match starting positions are more specific; the squad's listed position covers bench-only players.
        return [PlayerOption(player_id=key, name=item["name"], teams=sorted(item["teams"]),
                             positions=sorted(item["positions"] or item["listed"]), seasons=sorted(item["seasons"]))
                for key, item in sorted(found.items(), key=lambda pair: pair[1]["name"])]

    def resolve_team(self, team: str) -> str:
        return str(team).strip()

    def explain_metric(self, metric: str) -> MetricDefinition:
        if metric not in METRICS:
            raise ValueError(f"Unsupported soccer metric: {metric}")
        label, source, _subject, domain, _unit, description = METRICS[metric]
        return MetricDefinition(value=metric, label=label, category=domain.title(), description=description,
                                formula=description, qualifying_plays="Completed matches with this statistic recorded.",
                                interpretation={True: "Higher is better.", False: "Lower is better."}.get(
                                    HIGHER_IS_BETTER.get(metric), "Neither higher nor lower is better on its own."),
                                higher_is_better=HIGHER_IS_BETTER.get(metric),
                                limitations=["Some competitions and seasons have missing or incomplete match data."]
                                + (["xG rates each chance before the shot is taken; it says nothing about where the shot went.",
                                    "Matches without xG are left out, not counted as zero.",
                                    "Scoring more than xG in one period does not mean it will continue."]
                                   if metric in TEAM_XG_FIELDS or metric in PLAYER_XG_FIELDS else [])
                                + (["Available only for full seasons, and only when every stage of the season was published.",
                                    "These totals may differ from adding up the downloaded matches."]
                                   if metric in SEASON_METRICS else []))

    def default_plan(self, request: AnalysisRequest) -> AnalysisPlan:
        return AnalysisPlan(plan_id=stable_id("plan", request.model_dump()), question=request.question, scope=request.scope,
                            calls=[PlannedToolCall(tool="compare_soccer_windows", arguments={}, purpose="Compare measured soccer metrics."),
                                   PlannedToolCall(tool="find_representative_matches", arguments={}, purpose="Attach match context.")])

    def required_play_by_play_columns(self, request: AnalysisRequest) -> set[str]:
        return {"event_id", "date", "home_team_id", "away_team_id", "home_team", "away_team", "home_score", "away_score", "status", "season", "competition",
                "competition_stage", "match_status_detail", "match_notes", "home_shootout_score", "away_shootout_score"}

    def required_supplemental_datasets(self, request: AnalysisRequest) -> set[str]:
        return {"team_stats", "lineups", "key_events", "expected_goals", "match_analytics", "asa_analytics", "open_events",
                "understat_team_matches", "understat_player_matches", "understat_shots"}

    @staticmethod
    def _team_rows(schedule: pl.DataFrame, team_id: str) -> list[dict]:
        rows = []
        for item in schedule.iter_rows(named=True):
            if str(item.get("status", "")).lower() not in {"status_final", "status_full_time", "final"}:
                continue
            home = str(item.get("home_team_id")) == team_id
            away = str(item.get("away_team_id")) == team_id
            if not (home or away):
                continue
            scored = _number(item.get("home_score" if home else "away_score"))
            conceded = _number(item.get("away_score" if home else "home_score"))
            if scored is None or conceded is None:
                continue
            rows.append({"game_id": str(item["event_id"]), "date": str(item["date"])[:10], "goals_for": scored,
                         "goals_against": conceded, "points": 3 if scored > conceded else 1 if scored == conceded else 0,
                         "win": float(scored > conceded), "draw": float(scored == conceded), "loss": float(scored < conceded),
                         "opponent": item.get("away_team" if home else "home_team"), "home": home,
                         "competition": item.get("competition"), "competition_stage": item.get("competition_stage")})
        return sorted(rows, key=lambda row: (row["date"], row["game_id"]))

    def _competition_benchmarks(self, request: AnalysisRequest, datasets: dict[int, pl.DataFrame],
                                frames: dict[str, tuple[Any, list[dict]]], aggregates: list[AggregateEvidence],
                                ids: list[str], execution_id: str) -> list[AggregateEvidence]:
        """Rank the team among every club in the same competition and window on its result metrics.

        Only metrics recorded by the match results (the competition-wide schedule) are ranked, so no club's
        figure depends on a per-team download. Clubs with fewer than three completed matches are left out.
        """
        team = str(request.subject.id)
        measured = [item for item in aggregates if item.metric in BENCHMARK_METRICS]
        evidence: list[AggregateEvidence] = []
        empty = pl.DataFrame()
        for item in measured:
            summaries = []
            for label in ("baseline", "comparison"):
                window, _rows = frames[label]
                schedule = _match_window(datasets.get(window.season, empty), window.start_date, window.end_date)
                clubs = ({str(value) for column in ("home_team_id", "away_team_id") if column in schedule.columns
                          for value in schedule.get_column(column).drop_nulls().to_list()} if not schedule.is_empty() else set())
                values = {}
                for club in clubs:
                    value, matches = self._value(item.metric, self._team_rows(schedule, club), empty, empty, empty, club)
                    if value is not None and matches >= 3:
                        values[club] = value
                if team not in values or len(values) < 4:
                    summaries = []
                    break
                higher = HIGHER_IS_BETTER[item.metric]
                target = values[team]
                ordered = sorted(values.values(), reverse=higher)
                summaries.append({
                    "league_rank": ordered.index(target) + 1,
                    "league_percentile": 100 * sum(value <= target if higher else value >= target
                                                   for value in values.values()) / len(values),
                    "league_average_delta": target - sum(values.values()) / len(values),
                    "teams": len(values)})
            if len(summaries) != 2:
                continue
            for kind, label, unit in (("league_rank", "competition rank", "rank (1 is best)"),
                                      ("league_percentile", "competition percentile", "percentile"),
                                      ("league_average_delta", "distance from competition average", item.unit)):
                before, after = float(summaries[0][kind]), float(summaries[1][kind])
                payload = {"tool": "benchmark_against_competition", "metric": item.metric, "kind": kind,
                           "competition": request.scope.competition, "team": team,
                           "windows": [frames["baseline"][0].model_dump(), frames["comparison"][0].model_dump()]}
                evidence.append(AggregateEvidence(
                    evidence_id=stable_id("evidence", payload), metric=f"{kind}_{item.metric}", label=f"{item.label} {label}",
                    value=round(after - before, 4), baseline_value=round(before, 4), comparison_value=round(after, 4),
                    unit=unit, sample_size=item.sample_size, row_set_sha256=_sha(payload), dataset_manifest_ids=ids,
                    tool_execution_id=execution_id,
                    caveats=[f"Ranked among {summaries[0]['teams']} (baseline) and {summaries[1]['teams']} (comparison) clubs "
                             "with at least three completed matches in the same competition and window; ties share the best "
                             "rank. Not opponent-adjusted."],
                    context={"benchmark": "competition", "league_teams": summaries[1]["teams"],
                             "baseline_league_teams": summaries[0]["teams"], "base_metric": item.metric}))
        return evidence

    @staticmethod
    def _value(metric: str, rows: list[dict], stats: pl.DataFrame, lineups: pl.DataFrame, events: pl.DataFrame,
               subject_id: str, game_logs: pl.DataFrame | None = None, xg: pl.DataFrame | None = None,
               player_xg: pl.DataFrame | None = None) -> tuple[float | None, int]:
        games = {row["game_id"] for row in rows}
        if metric in TEAM_XG_FIELDS or metric in PLAYER_XG_FIELDS:
            player = metric in PLAYER_XG_FIELDS
            source = player_xg if player else xg
            fields = (PLAYER_XG_FIELDS if player else TEAM_XG_FIELDS)[metric]
            id_column = "athlete_id" if player else "team_id"
            if source is None or not {"game_id", id_column, *fields} <= set(source.columns):
                return None, 0
            by_game = {row["game_id"]: row for row in rows}
            values = []
            selected = source.filter(pl.col(id_column).cast(pl.String) == subject_id)
            selected = unique_records(selected, ["game_id"], "soccer expected-goals observation")
            for item in selected.iter_rows(named=True):
                game_id = str(item["game_id"])
                numbers = [numeric(item.get(field)) for field in fields]
                if game_id not in games or any(value is None for value in numbers):
                    continue
                value = numbers[0]
                if metric == "xg_difference_per_match":
                    value -= numbers[1]
                elif metric == "goals_minus_xg_per_match":
                    value = by_game[game_id]["goals_for"] - value
                elif metric == "goals_minus_xg":
                    value = numbers[1] - value
                values.append(value)
            return ((sum(values) if player else sum(values) / len(values)), len(values)) if values else (None, 0)
        if metric == "assists":
            logs = game_logs if game_logs is not None else pl.DataFrame()
            if not {"game_id", "assists"} <= set(logs.columns):
                return None, 0
            by_game: dict[str, float] = {}
            for item in logs.iter_rows(named=True):
                game_id = str(item["game_id"])
                number = _number(item.get("assists"))
                if game_id in games and number is not None:
                    by_game[game_id] = max(number, by_game.get(game_id, 0))
            return (sum(by_game.values()), len(by_game)) if by_game else (None, 0)
        if metric in {"points_per_match", "win_rate", "draw_rate", "loss_rate", "goals_for_per_match", "goals_against_per_match"}:
            if metric == "points_per_match":
                # Points are meaningful in group/league phases, not knockout ties.
                rows = [row for row in rows if row.get("competition") != "uefa.champions"
                        or row.get("competition_stage") in {"league-phase", "group-stage", "group-phase"}]
            field = {"points_per_match": "points", "win_rate": "win", "draw_rate": "draw", "loss_rate": "loss",
                     "goals_for_per_match": "goals_for", "goals_against_per_match": "goals_against"}[metric]
            return (sum(row[field] for row in rows) / len(rows), len(rows)) if rows else (None, 0)
        if metric in {"shots_per_match", "shots_on_target_per_match", "possession_pct"}:
            aliases = {"shots_per_match": ("total_shots", "shots"),
                       "shots_on_target_per_match": ("shots_on_target", "shots_on_goal"),
                       "possession_pct": ("possession_pct", "possession", "possession_percentage")}[metric]
            col = next((name for name in aliases if name in stats.columns), None)
            if col is None or not {"game_id", "team_id"} <= set(stats.columns):
                return None, 0
            values = [_number(item.get(col)) for item in stats.filter(pl.col("team_id").cast(pl.String) == subject_id).iter_rows(named=True)
                      if str(item["game_id"]) in games]
            valid = [value for value in values if value is not None]
            if metric == "possession_pct":
                valid = [value / 100 if value > 1 else value for value in valid]
            return (sum(valid) / len(valid), len(valid)) if valid else (None, 0)
        if metric == "appearances":
            return _appearances(games, lineups, events, subject_id)
        source = lineups if metric == "starts" else events
        if source.is_empty() or not {"game_id", "athlete_id"} <= set(source.columns):
            return None, 0
        covered_games = {str(value) for value in source.get_column("game_id").to_list()} & games
        matches = [item for item in source.filter(pl.col("athlete_id").cast(pl.String) == subject_id).iter_rows(named=True)
                   if str(item["game_id"]) in covered_games]
        if metric == "starts":
            return float(sum(item.get("starter") is True for item in matches)), len(covered_games)
        if metric == "goals":
            return float(sum(item.get("scoring_play") is True
                             and "own goal" not in (str(item.get("text", "")) + str(item.get("type", ""))).lower()
                             for item in matches)), len(covered_games)
        if metric == "cards":
            return float(sum("card" in str(item.get("type", "")).lower() for item in matches)), len(covered_games)
        return None, 0

    def analyze(self, request: AnalysisRequest, datasets: dict[int, pl.DataFrame], manifests: dict[int, DatasetManifest],
                supplemental: dict[str, dict[int, pl.DataFrame]] | None = None,
                supplemental_manifests: dict[str, dict[int, DatasetManifest]] | None = None) -> SoccerAnalysisResult:
        if request.scope.competition not in SOCCER_COMPETITIONS:
            raise ValueError("Select a supported soccer competition")
        subject = request.subject
        if subject is None:
            raise ValueError("Select a team or player")
        supplemental = supplemental or {}
        supplemental_manifests = supplemental_manifests or {}
        selected = request.metrics or DEFAULTS.get(request.analysis_domain, DEFAULTS["results"])
        if any(name in SEASON_METRICS for name in selected) and (
                request.scope.comparison_design != "full_seasons"
                or any(window.start_date or window.end_date for window in (request.scope.baseline, request.scope.comparison))):
            raise ValueError("Published season statistics require full-season comparisons without date filters")
        invalid = [name for name in selected if name not in METRICS or METRICS[name][2] != subject.type]
        if invalid:
            raise ValueError(f"Unsupported metrics for this soccer subject: {invalid}")
        started = perf_counter()
        started_at = datetime.now(UTC)
        used = list(manifests.values()) + [m for seasons in supplemental_manifests.values() for m in seasons.values()]
        ids = [item.manifest_id for item in used]
        frames = {}
        windows = [("baseline", request.scope.baseline)]
        if request.scope.comparison_design == "full_seasons":
            windows += [(f"season:{season}", request.scope.baseline.model_copy(update={
                "season": season, "start_date": None, "end_date": None}))
                for season in request.scope.included_seasons[1:-1]]
        windows.append(("comparison", request.scope.comparison))
        range_limitations = []
        for label, window in windows:
            schedule = _match_window(datasets.get(window.season, pl.DataFrame()), window.start_date, window.end_date)
            if subject.type == "team":
                rows = self._team_rows(schedule, str(subject.id))
            else:
                lineup = supplemental.get("lineups", {}).get(window.season, pl.DataFrame())
                if not {"athlete_id", "team_id", "game_id"} <= set(lineup.columns):
                    rows = []
                else:
                    player_entries = lineup.filter(pl.col("athlete_id").cast(pl.String) == str(subject.id))
                    player_games = set(player_entries.get_column("game_id").cast(pl.String).to_list())
                    teams = set(player_entries.get_column("team_id").cast(pl.String).to_list())
                    rows = [row for team in teams for row in self._team_rows(schedule, team)
                            if row["game_id"] in player_games]
                    rows = list({row["game_id"]: row for row in rows}.values())
            if not rows and label in {"baseline", "comparison"}:
                raise ValueError(f"No completed matches for the selected subject in the {label} window")
            if not rows:
                range_limitations.append(f"{soccer_season_label(request.scope.competition, window.season)}: "
                                          "no recorded completed matches for the selected subject; trend coverage is missing, not zero.")
            frames[label] = (window, rows)
        parameters = {"sport": "soccer", "competition": request.scope.competition, "subject": subject.model_dump(),
                      "baseline": request.scope.baseline.model_dump(), "comparison": request.scope.comparison.model_dump(), "metrics": selected}
        execution_id = stable_id("execution", parameters)
        aggregates = []
        gaps = []
        for name in selected:
            values = []
            for label in ("baseline", "comparison"):
                window, rows = frames[label]
                season = window.season
                stat = supplemental.get("team_stats", {}).get(season, pl.DataFrame())
                lineup = supplemental.get("lineups", {}).get(season, pl.DataFrame())
                events = supplemental.get("key_events", {}).get(season, pl.DataFrame())
                game_logs = supplemental.get("player_game_logs", {}).get(season, pl.DataFrame())
                xg = supplemental.get("expected_goals", {}).get(season, pl.DataFrame())
                player_xg = supplemental.get("player_expected_goals", {}).get(season, pl.DataFrame())
                if name in EVENT_METRICS:
                    values.append(event_value(name, rows, supplemental.get("open_events", {}).get(season, pl.DataFrame()), str(subject.id)))
                elif name in SEASON_METRICS:
                    frame = supplemental.get("season_statistics", {}).get(season, pl.DataFrame())
                    field = SEASON_METRICS[name]
                    if not frame.is_empty() and {field, "subject_id", "subject_type"} <= set(frame.columns):
                        frame = frame.filter((pl.col("subject_id") == str(subject.id)) & (pl.col("subject_type") == subject.type))
                    numbers = [numeric(value) for value in frame[field].to_list()] if field in frame.columns else []
                    appearances = frame["appearances"].sum() if "appearances" in frame.columns else 0
                    values.append((sum(numbers), int(appearances or 0)) if numbers and all(value is not None for value in numbers)
                                  and appearances else (None, 0))
                else:
                    if name in MATCH_METRICS:
                        source = MATCH_METRICS[name][1]
                        values.append(measured_value(name, rows, supplemental.get(source, {}).get(season, pl.DataFrame()), str(subject.id)))
                    else:
                        values.append(self._value(name, rows, stat, lineup, events, str(subject.id), game_logs, xg, player_xg))
            (before, before_n), (after, after_n) = values
            if before is None or after is None or not before_n or not after_n:
                gaps.append(name)
                continue
            payload = {**parameters, "metric": name, "before": before, "after": after}
            metric_caveats = [f"Baseline: {before_n} qualifying matches; comparison: {after_n} qualifying matches."]
            if name == "appearances":
                squads = [len(frames[label][1]) for label in ("baseline", "comparison")]
                metric_caveats = [f"Counts matches started or entered as a substitute. The player was in the squad for {squads[0]} baseline "
                                  f"and {squads[1]} comparison matches."]
                if (before_n, after_n) != tuple(squads):
                    metric_caveats.append(f"Matches on the bench with no recorded substitutions are left out: {squads[0] - before_n} baseline, "
                                          f"{squads[1] - after_n} comparison.")
            if name in EVENT_METRICS:
                metric_caveats.append(f"StatsBomb open-data covered sample: {before_n}/{len(frames['baseline'][1])} reference matches; "
                                      f"{after_n}/{len(frames['comparison'][1])} comparison matches. Not a full-season estimate.")
                if name == "open_xt_per_match":
                    signatures = []
                    for label in ("baseline", "comparison"):
                        window, sample = frames[label]
                        raw = supplemental.get("open_events", {}).get(window.season, pl.DataFrame())
                        scoped = raw.filter(pl.col("game_id").cast(pl.String).is_in([row["game_id"] for row in sample]))
                        signatures.append(set(scoped["xt_model_sha256"].drop_nulls().to_list())
                                          if "xt_model_sha256" in scoped.columns else set())
                    if len(signatures[0]) != 1 or signatures[0] != signatures[1]:
                        raise ValueError("Expected threat comparisons require one identical verified model hash in both windows")
            if name in MATCH_METRICS:
                metric_caveats.append(f"Coverage: baseline {before_n}/{len(frames['baseline'][1])} matches; "
                                      f"comparison {after_n}/{len(frames['comparison'][1])}. Missing is not zero.")
                if MATCH_METRICS[name][1] in {"match_analytics", "asa_analytics", "understat_team_matches"}:
                    metric_caveats.append(f"{MATCH_METRICS[name][1]}-reported values; separate from ESPN. The upstream model version is undisclosed; "
                                          "model stability across seasons is not verified. No alternate provider fills missing matches.")
            if name in SEASON_METRICS:
                metric_caveats = [f"ESPN published season totals: baseline {before_n} recorded appearances; comparison {after_n}. "
                                  "Separate from locally synced match totals; season/stage scope is recorded in the source dataset."]
            if name in TEAM_XG_FIELDS or name in PLAYER_XG_FIELDS:
                metric_caveats.append(f"Recorded ESPN xG coverage: baseline {before_n}/{len(frames['baseline'][1])} matches; "
                                      f"comparison {after_n}/{len(frames['comparison'][1])} matches. Missing values are excluded.")
                if name.startswith("goals_minus_xg"):
                    metric_caveats.append("Goals and xG use the same covered matches; their difference is descriptive, not a finishing-skill forecast.")
            aggregates.append(AggregateEvidence(
                evidence_id=stable_id("evidence", payload), metric=name, label=METRICS[name][0],
                value=round(after - before, 6), baseline_value=round(before, 6), comparison_value=round(after, 6),
                unit=METRICS[name][4], sample_size=after_n, row_set_sha256=_sha(payload), dataset_manifest_ids=ids,
                tool_execution_id=execution_id,
                caveats=metric_caveats,
                context={"baseline_sample": before_n, "comparison_sample": after_n,
                         **({"provider": "fotmob" if MATCH_METRICS[name][1] == "match_analytics" else
                               "asa" if MATCH_METRICS[name][1] == "asa_analytics" else
                               "understat" if MATCH_METRICS[name][1] == "understat_team_matches" else "espn",
                             "source_dataset": MATCH_METRICS[name][1], "measurement_grain": "team_match",
                             "provider_model_version": "undisclosed"} if name in MATCH_METRICS else {}),
                         "sample_definition": "Metric-specific qualifying observations; see definition and coverage caveats."},
            ))
        if not aggregates:
            if any(name in SEASON_METRICS for name in selected):
                raise ValueError("No comparable published season statistics are recorded for both windows. "
                                 "Check source coverage and resync match results/lineups if competition stages are missing.")
            if any(name in TEAM_XG_FIELDS or name in PLAYER_XG_FIELDS for name in selected):
                raise ValueError("No comparable soccer metrics have coverage in both selected windows. "
                                 "Sync Team Match Statistics (and lineups for players), then select windows with recorded ESPN xG; "
                                 "historical coverage varies and missing values cannot be estimated.")
            raise ValueError("No comparable soccer metrics have coverage in both selected windows")
        execution = ToolExecutionRecord(execution_id=execution_id, tool="compare_soccer_windows", parameters=parameters,
                                        started_at=started_at, duration_ms=round((perf_counter() - started) * 1000),
                                        result_sha256=_sha([a.model_dump() for a in aggregates]), dataset_manifest_ids=ids)
        labels = (soccer_season_label(request.scope.competition, request.scope.baseline.season),
                  soccer_season_label(request.scope.competition, request.scope.comparison.season))
        if labels[0] == labels[1]:
            labels = ("Reference", "Comparison")
        chart = ChartArtifact(chart_id=stable_id("chart", parameters), title="Soccer metric comparison",
                              specification=metric_row_comparison_spec(
                                  [{"metric": a.label, "window": label, "value": value, "unit": a.unit}
                                   for a in aggregates for label, value in zip(labels, (a.baseline_value, a.comparison_value), strict=True)],
                                  series_field="window", series_order=labels),
                              evidence_ids=[a.evidence_id for a in aggregates])
        from sports_analyst.plugins.soccer_trends import monthly_evidence, seasonal_evidence

        seasonal, trend, seasonal_limitations = seasonal_evidence(
            self, request, frames, supplemental, aggregates, METRICS, execution_id, ids)
        monthly, monthly_limitations = monthly_evidence(self, request, frames, supplemental, aggregates, METRICS, execution_id, ids)
        aggregates.extend(seasonal)
        aggregates.extend(monthly)
        if subject.type == "team":
            aggregates.extend(self._competition_benchmarks(request, datasets, frames, aggregates, ids, execution_id))
        execution = execution.model_copy(update={"result_sha256": _sha([a.model_dump() for a in aggregates]),
            "parameters": {**parameters, "monthly_context": {
                "method": "Recompute metric from recorded match observations by calendar YYYY-MM, preserving window and source",
                "metrics": sorted({item.context["measure"]["field"] for item in monthly})},
                "included_seasons": request.scope.included_seasons}})
        plays = []
        for label, (window, rows) in frames.items():
            schedule = datasets.get(window.season, pl.DataFrame())
            for row in rows[:3]:
                match = schedule.filter(pl.col("event_id").cast(pl.String) == row["game_id"]).to_dicts()[0]
                event_frame = supplemental.get("key_events", {}).get(window.season, pl.DataFrame())
                timeline = []
                has_event_section = False
                if {"game_id", "text"} <= set(event_frame.columns):
                    match_events = event_frame.filter(pl.col("game_id").cast(pl.String) == row["game_id"])
                    if "event_sequence" in match_events.columns:
                        match_events = match_events.sort("event_sequence", nulls_last=True)
                    has_event_section = not match_events.is_empty()
                    team_sides = {str(match.get("home_team_id") or ""): "home",
                                  str(match.get("away_team_id") or ""): "away"}
                    timeline = [{"clock": str(event.get("clock") or ""), "text": str(event.get("text") or ""),
                                 **{key: event.get(key) for key in ("id", "provider", "team_id", "athlete_id", "athlete_name",
                                     "period", "field_position_x", "field_position_y", "coordinate_system", "shirt_number", "position")},
                                 **({"sequence": str(event["event_sequence"])} if event.get("event_sequence") is not None else {}),
                                 "type": str(event.get("type") or ""),
                                 "player_in": str(event.get("player_in") or ""),
                                 "player_out": str(event.get("player_out") or ""),
                                 "side": team_sides.get(str(event.get("team_id") or ""), "neutral")
                                         if event.get("team_id") else "neutral",
                                 "scoring_play": event.get("scoring_play") is True}
                                for event in match_events.to_dicts()
                                if event.get("text")]
                description = f"{match.get('home_team')} {match.get('home_score')}–{match.get('away_score')} {match.get('away_team')} · {row['date']}"
                xg_frame = supplemental.get("expected_goals", {}).get(window.season, pl.DataFrame())
                match_xg = {}
                if {"game_id", "team_id", "expected_goals"} <= set(xg_frame.columns):
                    match_xg = {str(item["team_id"]): numeric(item.get("expected_goals"))
                                for item in xg_frame.filter(pl.col("game_id").cast(pl.String) == row["game_id"]).iter_rows(named=True)}
                home_xg = match_xg.get(str(match.get("home_team_id")))
                away_xg = match_xg.get(str(match.get("away_team_id")))
                analytics_frame = supplemental.get("match_analytics", {}).get(window.season, pl.DataFrame())
                analytics = analytics_frame.filter(pl.col("game_id").cast(pl.String) == row["game_id"]).to_dicts() if (
                    "game_id" in analytics_frame.columns) else []
                from sports_analyst.datasets.soccer.understat import DATASETS as UNDERSTAT_DATASETS
                from sports_analyst.datasets.soccer.understat import tablet_rows

                understat_analytics = tablet_rows(row["game_id"], {
                    name: supplemental.get(name, {}).get(window.season, pl.DataFrame()) for name in UNDERSTAT_DATASETS})
                analytics.extend(understat_analytics)
                open_frame = supplemental.get("open_events", {}).get(window.season, pl.DataFrame())
                open_match = open_frame.filter(pl.col("game_id").cast(pl.String) == row["game_id"]) if (
                    "game_id" in open_frame.columns) else pl.DataFrame()
                if "sequence" in open_match.columns:
                    open_match = open_match.sort("sequence")
                visual_fields = [field for field in ("id", "provider", "sequence", "coordinate_system", "duration",
                                 "provider_player_id", "event_type", "minute", "second", "period", "player_name", "team_id",
                                 "start_x", "start_y", "end_x", "end_y", "xg", "xt", "outcome", "possession",
                                 "play_pattern", "body_part", "technique", "under_pressure", "pass_height", "pass_length",
                                 "pass_recipient_name", "shot_type", "duel_type", "spadl_result") if field in open_match.columns]
                plays.append(PlayEvidence(
                    sport="soccer", evidence_id=stable_id("evidence", {"game": row["game_id"], "window": label}),
                    season=window.season, game_id=row["game_id"], play_id=0, team=str(subject.id), description=description,
                    metric_value=row["goals_for"], supporting=True,
                    window=label if label in {"baseline", "comparison"} else None, evidence_role="typical",
                    dataset_manifest_id=manifests[window.season].manifest_id, tool_execution_id=execution_id,
                    visualization=PlayVisualization(sport="soccer", game_date=row["date"],
                        competition_stage=match.get("competition_stage"), match_status_detail=match.get("match_status_detail"),
                        match_notes=match.get("match_notes"),
                        home_shootout_score=_number(match.get("home_shootout_score")),
                        away_shootout_score=_number(match.get("away_shootout_score")),
                        home_team_name=str(match.get("home_team") or ""), away_team_name=str(match.get("away_team") or ""),
                        home_score=int(_number(match.get("home_score")) or 0), away_score=int(_number(match.get("away_score")) or 0),
                        home_expected_goals=home_xg, away_expected_goals=away_xg,
                        source_packages=["play_by_play", *(["key_events"] if has_event_section else []),
                                         *(["match_analytics"] if analytics else []),
                                         *([name for name in UNDERSTAT_DATASETS if
                                             window.season in supplemental.get(name, {})] if understat_analytics else []),
                                         *(["expected_goals"] if home_xg is not None or away_xg is not None else [])],
                        soccer_timeline=timeline, soccer_analytics=analytics,
                        soccer_actions=[{**action, "team_name": {
                            str(match.get("home_team_id")): match.get("home_team"),
                            str(match.get("away_team_id")): match.get("away_team"),
                        }.get(str(action.get("team_id")))} for action in
                            open_match.select(visual_fields).head(1000).to_dicts()] if visual_fields else [],
                        soccer_actions_count=open_match.height,
                        soccer_analytics_manifest_ids=[m.manifest_id for m in
                            [supplemental_manifests.get("match_analytics", {}).get(window.season),
                             *[supplemental_manifests.get(name, {}).get(window.season) for name in UNDERSTAT_DATASETS],
                             supplemental_manifests.get("open_events", {}).get(window.season)] if m]),
                ))
        caveats = ["ESPN soccer coverage varies by match and competition; missing match sections are excluded from metric denominators.",
                   *range_limitations, *seasonal_limitations, *monthly_limitations]
        if request.scope.competition == "uefa.champions":
            caveats.append("Champions League comparisons are match-level, not aggregate-tie or qualification results. "
                           "Recorded scores include extra time but exclude shootout tallies; tied scores count as draws. "
                           "Points per match uses only matches with a recorded group/league phase. "
                           "Season windows can mix qualifying, league/group and knockout opponents; use date ranges to narrow the context.")
        for source, season_manifests in supplemental_manifests.items():
            if source not in {"team_stats", "lineups", "key_events", "expected_goals", "player_expected_goals"}:
                continue
            for season, manifest in season_manifests.items():
                expected = manifest.coverage.get("expected_matches", 0)
                recorded = manifest.coverage.get("recorded_matches", 0)
                if expected and recorded < expected:
                    caveats.append(f"{source.replace('_', ' ').title()} {soccer_season_label(request.scope.competition, season)}: "
                                   f"{recorded} of {expected} completed matches have a stored section.")
        if gaps:
            caveats.append(f"Unavailable in both windows: {', '.join(gaps)}")
        return SoccerAnalysisResult(aggregates, plays, [trend or chart], [execution], caveats)
