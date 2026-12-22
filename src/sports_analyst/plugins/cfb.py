"""Recorded game statistics and explicitly modeled, attributed CFB play values."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter

import polars as pl

from sports_analyst.analysis.ordering import canonical_records, unique_records
from sports_analyst.datasets.cfb import CFB_DATASETS
from sports_analyst.datasets.cfb_league_files import LEAGUE_DATASETS
from sports_analyst.datasets.cfb_rendering import is_nullified
from sports_analyst.models import (
    AggregateEvidence,
    AnalysisOptions,
    AnalysisPlan,
    ChartArtifact,
    ComparisonWindowOption,
    MetricDefinition,
    MetricOption,
    PlannedToolCall,
    PlayEvidence,
    PlayVisualization,
    ToolDefinition,
    ToolExecutionRecord,
    stable_id,
)
from sports_analyst.plugins.cfb_context import CONTEXT_LABELS, CONTEXT_METRICS, context_frame, context_values
from sports_analyst.plugins.cfb_evidence import select_plays
from sports_analyst.plugins.cfb_league import LEAGUE_METRICS, league_evidence
from sports_analyst.plugins.cfb_league import definition as league_definition
from sports_analyst.plugins.cfb_league_box import box_league_evidence
from sports_analyst.plugins.cfb_opponents import SCHEDULE_ADJUSTED, schedule_adjusted_evidence
from sports_analyst.plugins.cfb_opponents import definition as schedule_adjusted_definition
from sports_analyst.presentation.charts import metric_row_comparison_spec, season_range_comparison_spec

# label, subject, domain, numerator, denominator (None means per game), unit
METRICS = {
    "win_rate": ("Win rate", "team", "results", "win", "games", "rate"),
    "points_per_game": ("Points scored/game", "team", "results", "points", None, "points"),
    "points_allowed_per_game": ("Points allowed/game", "team", "results", "points_allowed", None, "points"),
    "total_yards_per_game": ("Total yards/game", "team", "offense", "total_yards", None, "yards"),
    "passing_yards_per_game": ("Net passing yards/game", "team", "offense", "passing_yards", None, "yards"),
    "net_yards_per_pass_attempt": ("Net passing yards/attempt", "team", "offense", "passing_yards", "passing_attempts", "yards"),
    "rushing_yards_per_game": ("Rushing yards/game", "team", "offense", "rushing_yards", None, "yards"),
    "yards_per_rush": ("Yards/rush", "team", "offense", "rushing_yards", "rushing_attempts", "yards"),
    "third_down_rate": ("Third-down conversion rate", "team", "offense", "third_down_conversions", "third_down_attempts", "rate"),
    "fourth_down_rate": ("Fourth-down conversion rate", "team", "offense", "fourth_down_conversions", "fourth_down_attempts", "rate"),
    "turnovers_per_game": ("Turnovers/game", "team", "offense", "turnovers", None, "turnovers"),
    "passing_completions": ("Passing completions", "player", "quarterback", "passing_completions", "total", "count"),
    "passing_attempts": ("Passing attempts", "player", "quarterback", "passing_attempts", "total", "count"),
    "completion_rate": ("Completion rate", "player", "quarterback", "passing_completions", "passing_attempts", "rate"),
    "passing_yards": ("Passing yards", "player", "quarterback", "passing_yards", "total", "yards"),
    "passing_yards_per_attempt": ("Passing yards/attempt", "player", "quarterback", "passing_yards", "passing_attempts", "yards"),
    "passing_touchdowns": ("Passing touchdowns", "player", "quarterback", "passing_touchdowns", "total", "touchdowns"),
    "passing_interceptions": ("Passing interceptions", "player", "quarterback", "passing_interceptions", "total", "interceptions"),
    "rushing_attempts": ("Rushing attempts", "player", "rushing", "rushing_attempts", "total", "count"),
    "rushing_yards": ("Rushing yards", "player", "rushing", "rushing_yards", "total", "yards"),
    "rushing_yards_per_attempt": ("Rushing yards/attempt", "player", "rushing", "rushing_yards", "rushing_attempts", "yards"),
    "rushing_touchdowns": ("Rushing touchdowns", "player", "rushing", "rushing_touchdowns", "total", "touchdowns"),
    "receptions": ("Receptions", "player", "receiving", "receptions", "total", "count"),
    "receiving_yards": ("Receiving yards", "player", "receiving", "receiving_yards", "total", "yards"),
    "yards_per_reception": ("Yards/reception", "player", "receiving", "receiving_yards", "receptions", "yards"),
    "receiving_touchdowns": ("Receiving touchdowns", "player", "receiving", "receiving_touchdowns", "total", "touchdowns"),
    # Team defense: the opponent's recorded offense in the same game, plus the team's own defensive box score.
    "yards_allowed_per_game": ("Yards allowed/game", "team", "defense", "opp_total_yards", None, "yards"),
    "passing_yards_allowed_per_game": ("Net passing yards allowed/game", "team", "defense", "opp_passing_yards", None, "yards"),
    "net_yards_per_pass_allowed": ("Net passing yards allowed/attempt", "team", "defense", "opp_passing_yards",
                                   "opp_passing_attempts", "yards"),
    "rushing_yards_allowed_per_game": ("Rushing yards allowed/game", "team", "defense", "opp_rushing_yards", None, "yards"),
    "yards_per_rush_allowed": ("Yards/rush allowed", "team", "defense", "opp_rushing_yards", "opp_rushing_attempts", "yards"),
    "opponent_third_down_rate": ("Opponent third-down conversion rate", "team", "defense", "opp_third_down_conversions",
                                 "opp_third_down_attempts", "rate"),
    "takeaways_per_game": ("Takeaways/game", "team", "defense", "takeaways", None, "turnovers"),
    "sacks_per_game": ("Sacks/game", "team", "defense", "sacks", None, "sacks"),
    "tackles_for_loss_per_game": ("Tackles for loss/game", "team", "defense", "tackles_for_loss", None, "count"),
    "passes_defended_per_game": ("Passes defended/game", "team", "defense", "passes_defended", None, "count"),
    "qb_hurries_per_game": ("QB hurries/game", "team", "defense", "qb_hurries", None, "count"),
    # Defenders: per game in which ESPN lists the player in the defensive box score.
    "defender_tackles_per_game": ("Tackles/game", "player", "defender", "def_tackles", None, "count"),
    "defender_solo_tackles_per_game": ("Solo tackles/game", "player", "defender", "def_solo_tackles", None, "count"),
    "defender_tackles_for_loss_per_game": ("Tackles for loss/game", "player", "defender", "def_tackles_for_loss", None, "count"),
    "defender_sacks_per_game": ("Sacks/game", "player", "defender", "def_sacks", None, "sacks"),
    "defender_passes_defended_per_game": ("Passes defended/game", "player", "defender", "def_passes_defended", None, "count"),
    "defender_interceptions_per_game": ("Interceptions/game", "player", "defender", "def_interceptions", None, "interceptions"),
    "defender_qb_hurries_per_game": ("QB hurries/game", "player", "defender", "def_qb_hurries", None, "count"),
}
DEFAULTS = {
    domain: [key for key, item in METRICS.items() if item[2] == domain]
    for domain in ("results", "offense", "defense", "quarterback", "rushing", "receiving", "defender")
}
# Volume-per-game lines stay selectable but are not defaults; the rates and havoc counts carry the comparison.
DEFAULTS["defense"] = ["yards_allowed_per_game", "net_yards_per_pass_allowed", "yards_per_rush_allowed",
                       "opponent_third_down_rate", "takeaways_per_game", "sacks_per_game", "tackles_for_loss_per_game"]
DEFAULTS["defender"] = ["defender_tackles_per_game", "defender_tackles_for_loss_per_game", "defender_sacks_per_game",
                        "defender_passes_defended_per_game", "defender_interceptions_per_game"]
TEAM_DOMAINS = {"results", "offense", "defense"}
DOMAIN_LABELS = {"defender": "Defense"}
DOMAIN_DESCRIPTIONS = {
    "results": "Wins, points scored and points allowed per game.",
    "offense": "Yards, conversion rates and turnovers per game.",
    "defense": "Yards and conversions allowed, takeaways, sacks and tackles for loss per game.",
    "quarterback": "A passer's completions, yards, touchdowns and interceptions.",
    "rushing": "A runner's carries, yards and touchdowns.",
    "receiving": "A receiver's catches, yards and touchdowns.",
    "defender": "A defender's tackles, tackles for loss, sacks, passes defended and interceptions per game.",
}
DATASET_DESCRIPTIONS = {
    "schedules": "Game dates, opponents and final scores.",
    "team_stats": "Team yards, conversions and turnovers per game, and the same figures allowed on defense.",
    "player_stats": "Player passing, rushing, receiving and defensive box scores per game.",
    "rosters": "Player names, positions and classes.",
    "scoring_events": "Each score with its time and type.",
    "recorded_plays": "Recorded plays for play examples.",
}

# Metric -> (modeled field, reducer, play-type filter, structured athlete role).
# Advanced metrics are optional, not part of the cheap box-score defaults.
ADVANCED = {
    "epa_per_play": ("epa", "mean", None, None),
    "passing_epa_per_play": ("epa", "mean", "pass", None),
    "rushing_epa_per_play": ("epa", "mean", "rush", None),
    "epa_success_rate": ("epa", "success", None, None),
    "offensive_wpa": ("wpa", "sum", None, None),
    "passing_cpoe": ("cpoe", "mean", "pass", None),
    "pass_over_expected": ("pass_oe", "mean", None, None),
    "expected_pass_rate": ("xpass", "mean", None, None),
    "player_passing_epa": ("epa", "mean", "pass", "passer_id"),
    "player_passing_wpa": ("wpa", "sum", "pass", "passer_id"),
    "player_passing_cpoe": ("cpoe", "mean", "pass", "passer_id"),
    "player_rushing_epa": ("epa", "mean", "rush", "rusher_id"),
    "player_rushing_wpa": ("wpa", "sum", "rush", "rusher_id"),
    "player_receiving_epa": ("epa", "mean", "pass", "receiver_id"),
    "player_receiving_wpa": ("wpa", "sum", "pass", "receiver_id"),
}
for key, label, subject, domain, unit in [
    ("epa_per_play", "EPA/play", "team", "offense", "points"),
    ("passing_epa_per_play", "EPA/pass play", "team", "offense", "points"),
    ("rushing_epa_per_play", "EPA/rush", "team", "offense", "points"),
    ("epa_success_rate", "Success rate (EPA above zero)", "team", "offense", "rate"),
    ("offensive_wpa", "Offensive win probability added", "team", "offense", "probability"),
    ("passing_cpoe", "Completion rate over expected", "team", "offense", "percentage_points"),
    ("pass_over_expected", "Pass rate over expected", "team", "offense", "percentage_points"),
    ("expected_pass_rate", "Expected pass rate", "team", "offense", "rate"),
    ("player_passing_epa", "Passing EPA/play", "player", "quarterback", "points"),
    ("player_passing_wpa", "Passing win probability added", "player", "quarterback", "probability"),
    ("player_passing_cpoe", "Completion rate over expected", "player", "quarterback", "percentage_points"),
    ("player_rushing_epa", "EPA/rush", "player", "rushing", "points"),
    ("player_rushing_wpa", "Rushing win probability added", "player", "rushing", "probability"),
    ("player_receiving_epa", "EPA/target", "player", "receiving", "points"),
    ("player_receiving_wpa", "Receiving win probability added", "player", "receiving", "probability"),
]:
    METRICS[key] = (label, subject, domain, ADVANCED[key][0], None, unit)


for key, (label, subject, domain) in CONTEXT_LABELS.items():
    METRICS[key] = (label, subject, domain, CONTEXT_METRICS[key][0], None, "yards")


def sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


@dataclass
class CFBResult:
    aggregate_evidence: list
    play_evidence: list
    charts: list
    executions: list
    caveats: list[str]


# Only rates and per-game outcomes: season totals also depend on games played.
HIGHER_IS_BETTER = {
    "win_rate": True, "points_per_game": True, "points_allowed_per_game": False, "total_yards_per_game": True,
    "passing_yards_per_game": True, "net_yards_per_pass_attempt": True, "rushing_yards_per_game": True, "yards_per_rush": True,
    "third_down_rate": True, "fourth_down_rate": True, "turnovers_per_game": False, "completion_rate": True,
    "passing_yards_per_attempt": True, "rushing_yards_per_attempt": True, "yards_per_reception": True,
    **{metric: metric.startswith("defender_") or metric in {
        "takeaways_per_game", "sacks_per_game", "tackles_for_loss_per_game", "passes_defended_per_game", "qb_hurries_per_game"}
       for metric, item in METRICS.items() if item[2] in {"defense", "defender"}},
}
NEUTRAL_ADVANCED_METRICS = {"pass_over_expected", "expected_pass_rate"}
# Modeled efficiency (EPA, success, WPA, CPOE) reads higher-is-better, as explain_metric states; play-mix tendencies and
# target-depth context stay without a direction.
HIGHER_IS_BETTER.update({metric: True for metric in ADVANCED
                         if metric not in NEUTRAL_ADVANCED_METRICS and metric not in CONTEXT_METRICS})
HIGHER_IS_BETTER.update({metric: item[2] for metric, item in SCHEDULE_ADJUSTED.items()})
HIGHER_IS_BETTER.update({metric: item[3] for metric, item in LEAGUE_METRICS.items()})
# Neutral on purpose, listed so that only an unclassified metric is logged. Offensive totals follow games played.
HIGHER_IS_BETTER.update(dict.fromkeys((
    *NEUTRAL_ADVANCED_METRICS, *CONTEXT_METRICS, "passing_completions", "passing_attempts", "passing_yards",
    "passing_touchdowns", "passing_interceptions", "rushing_attempts", "rushing_yards", "rushing_touchdowns",
    "receptions", "receiving_yards", "receiving_touchdowns")))
ADVANCED_DESCRIPTIONS = {
    "epa": "Average expected points added: how much each play changed the points the offense could expect to score.",
    "wpa": "Total change in the team's chance of winning across these plays.",
    "cpoe": "Completion rate compared with what a model expects for passes of the same difficulty, in percentage points.",
    "pass_oe": "How much more often the team passed than a model expects in the same situations, in percentage points.",
    "xpass": "How often a model expects an average team to pass in the situations this team faced.",
}
ADVANCED_FORMULAS = {
    "epa": "total EPA / plays",
    "wpa": "sum of win probability added",
    "cpoe": "average of 100 × (completed − expected completion chance)",
    "pass_oe": "average of 100 × (passed − expected pass chance)",
    "xpass": "average expected pass chance",
}
DEFENSE_LIMITATIONS = {
    "defense": [
        "Allowed figures are the opponent's recorded box score in the same game; they also reflect the opponent's offense and pace.",
        "Sacks, tackles for loss, passes defended and hurries are summed from ESPN's defensive box score; "
        "games without one are excluded, not counted as zero.",
    ],
    "defender": [
        "Per game counts only games in which ESPN lists the player in the defensive box score; "
        "ESPN omits defenders with no recorded statistic, so quiet appearances are not in the denominator.",
        "Box-score credit is not snap-weighted: ESPN does not publish college snap counts or on-field lineups.",
        "Tackles for loss include sacks; passes defended can include interceptions, depending on the scorer.",
    ],
}


class CFBPlugin:
    sport_id = "cfb"
    display_name = "College Football"

    def tools(self):
        return [
            ToolDefinition(name="compare_cfb_windows", description="Compare recorded FBS/FCS team and offensive-player game statistics."),
            ToolDefinition(name="find_cfb_game_evidence", description="Open recorded game context and scoring evidence."),
            ToolDefinition(name="explain_metric", description="Explain qualifying games, numerator, denominator, and coverage."),
        ]

    def analysis_options(self, manifests, context=None):
        years = sorted({manifest.season for manifest in manifests})
        return AnalysisOptions(
            sport="cfb",
            teams=[],
            available_seasons=years,
            syncable_seasons=[],
            metrics=[
                MetricOption(
                    value=name,
                    label=item[0],
                    category=item[2],
                    description=self.explain_metric(name).description,
                    analysis_domain=item[2],
                    available_seasons=years,
                    subject_types=[item[1]],
                )
                for name, item in METRICS.items()
            ],
            default_metrics=DEFAULTS["results"],
            default_metrics_by_domain=DEFAULTS,
            analysis_domains=[
                {
                    "value": name,
                    "label": DOMAIN_LABELS.get(name, name.title()),
                    "description": DOMAIN_DESCRIPTIONS[name],
                    "subject_type": "team" if name in TEAM_DOMAINS else "player",
                }
                for name in DEFAULTS
            ],
            comparison_windows=[
                ComparisonWindowOption(value="full_seasons", label="Season range",
                                       description="Every season from the first through the last, each shown in the trend."),
                ComparisonWindowOption(value="date_ranges", label="Date ranges", description="Compare games within selected dates."),
                ComparisonWindowOption(value="week_ranges", label="Week ranges", description="Compare two sets of weeks, using ESPN's week numbers."),
                ComparisonWindowOption(value="head_to_head", label="Head-to-head",
                                       description="Compare two schools or two players over the same season or seasons."),
            ],
            subject_types=[{"value": "team", "label": "Team"}, {"value": "player", "label": "Player"}],
            week_values=list(range(1, 23)),
            split_dimensions=[],
            syncable_datasets=[*LEAGUE_DATASETS, *CFB_DATASETS],
            dataset_min_seasons={dataset: None for dataset in [*LEAGUE_DATASETS, *CFB_DATASETS]},
            data_setup={
                "required_datasets": ["league_schedules", "league_team_boxscores", "league_conferences"],
                "recommended_datasets": ["league_player_boxscores", "schedules", "team_stats", "player_stats", "rosters",
                                         "scoring_events"],
                "label": "College football data",
                "description": "National schedules and box scores cover every FBS and FCS school. Game details download "
                               "one school at a time.",
                "descriptions": {
                    **DATASET_DESCRIPTIONS,
                    **{name: item.description for name, item in LEAGUE_DATASETS.items()},
                    "enriched_plays": "Optional per-game SportsDataverse EPA/WPA pipeline; modeled values, not observed statistics.",
                },
            },
        )

    @staticmethod
    def resolve_team(team):
        if not str(team).isdigit():
            raise ValueError("Select an ESPN college-football team")
        return str(team)

    def default_plan(self, request):
        return AnalysisPlan(
            plan_id=stable_id("plan", request.model_dump()),
            question=request.question,
            scope=request.scope,
            calls=[
                PlannedToolCall(
                    tool="compare_cfb_windows",
                    arguments={"subject": request.subject.model_dump()},
                    purpose="Compare verified selected-subject game statistics.",
                )
            ],
        )

    @staticmethod
    def required_play_by_play_columns(request):
        return set()  # CFB's primary dataset is schedules, not national play-by-play.

    @staticmethod
    def required_supplemental_datasets(request):
        return {"team_stats", "player_stats", "scoring_events", "recorded_plays"} | (
            {"enriched_plays"} if set(request.metrics) & ADVANCED.keys() else set())

    def explain_metric(self, metric):
        if metric in SCHEDULE_ADJUSTED:
            return schedule_adjusted_definition(metric)
        if metric in LEAGUE_METRICS:
            return league_definition(metric)
        if metric not in METRICS:
            raise ValueError("Unsupported college-football metric")
        label, subject, domain, numerator, denominator, unit = METRICS[metric]
        if metric in CONTEXT_METRICS:
            field, _, kind, role = CONTEXT_METRICS[metric]
            return MetricDefinition(value=metric, label=label, category=domain,
                description="Average distance the ball traveled past the line of scrimmage before the catch." if field == "air_yards"
                else "Average yards gained after the catch.",
                formula=f"total {field.replace('_', ' ')} / {'completions' if kind == 'complete' else 'passes'} with a recorded catch spot",
                qualifying_plays="Plays whose description says where the ball was caught or thrown to"
                + (", credited to this player." if role else "."),
                interpretation="Neither higher nor lower is better on its own; it describes style of play.",
                higher_is_better=None, limitations=["Plays without a recorded catch spot are left out, not counted as zero.",
                    "Coverage varies by season and game, so this may not reflect the whole season."])
        if metric in ADVANCED:
            field, reducer, kind, role = ADVANCED[metric]
            return MetricDefinition(
                value=metric,
                label=label,
                category=domain,
                description="Share of plays that improved the offense's expected points." if reducer == "success"
                else ADVANCED_DESCRIPTIONS[field],
                formula="plays with EPA above zero / plays" if reducer == "success" else ADVANCED_FORMULAS[field],
                qualifying_plays=f"{(kind or 'scrimmage').capitalize()} plays the model could score"
                + (", credited to this player." if role else "."),
                interpretation="Neither higher nor lower is better on its own; it describes play calling."
                if metric in NEUTRAL_ADVANCED_METRICS else "Higher is better. It is not adjusted for the strength of opponents.",
                higher_is_better=None if metric in NEUTRAL_ADVANCED_METRICS else True,
                limitations=[
                    "Estimated by SportsDataverse models, not recorded in the box score. Plays the model could not score are left out.",
                    "The models have not been checked separately for FCS teams or older seasons.",
                    *(["Win probability here does not use betting lines, and depends heavily on when in the game a play happened."]
                      if field == "wpa" else []),
                    *(["Counts every recorded target, not only catches."] if role == "receiver_id" else []),
                ],
            )
        top, bottom = (re.sub(r"\bopp ", "opponent ", re.sub(r"^def ", "", str(name or "").replace("_", " "))) for name in (numerator, denominator))
        top = {"win": "wins", "qb hurries": "quarterback hurries"}.get(top, top)
        formula = (f"total {top}" if denominator == "total" else f"total {top} / total {bottom}" if denominator else f"total {top} / games").replace("total total", "total")
        average = f"{top.capitalize()} divided by {bottom}." if denominator and denominator != "total" else (
            f"Total {top} in the games counted." if denominator else f"Average {top} per game.")
        return MetricDefinition(
            value=metric,
            label=label,
            category=domain,
            description=average,
            formula=formula,
            qualifying_plays="Completed games with these statistics recorded.",
            interpretation={True: "Higher is better. ", False: "Lower is better. "}.get(HIGHER_IS_BETTER.get(metric), "")
            + "It is not adjusted for the strength of opponents.",
            higher_is_better=HIGHER_IS_BETTER.get(metric),
            limitations=[
                "Games without this statistic are left out, not counted as zero.",
                "Differences in schedule, FCS opponents and transfers can affect comparisons.",
                *DEFENSE_LIMITATIONS.get(domain, []),
            ],
        )

    @staticmethod
    def window(schedule, window, request):
        filtered = schedule.filter(pl.col("completed") == True)  # noqa: E712
        if request.scope.season_type != "ALL":
            filtered = filtered.filter(pl.col("season_type") == request.scope.season_type)
        if window.start_date:
            filtered = filtered.filter(pl.col("date").str.slice(0, 10) >= window.start_date)
        if window.end_date:
            filtered = filtered.filter(pl.col("date").str.slice(0, 10) <= window.end_date)
        if request.scope.comparison_design == "week_ranges":
            filtered = filtered.filter(pl.col("week").is_between(*window.weeks))
        return filtered

    @staticmethod
    def value(metric, schedule, stats, subject):
        _, _, _, numerator, denominator, _ = METRICS[metric]
        games = set(schedule["game_id"].to_list())
        if metric in CONTEXT_METRICS:
            values, _ = context_values(metric, schedule, stats, subject)
            return (sum(values) / len(values), len(values)) if values else (None, 0)
        if metric in ADVANCED:
            field, reducer, kind, role = ADVANCED[metric]
            identifier = role or "team_id"
            required = {"game_id", "play_id", "scrimmage", identifier, field} | ({kind} if kind else set())
            if not required <= set(stats.columns):
                return None, 0
            values = stats.filter(pl.col("game_id").is_in(games) & pl.col("scrimmage") & (pl.col(identifier) == subject.id))
            if not values.is_empty():
                values = values.filter(pl.Series([not is_nullified(row) for row in values.to_dicts()]))
            if kind:
                values = values.filter(pl.col(kind))
            values = (
                values.drop_nulls(field)
                .with_columns(pl.col(field).cast(pl.Float64))
                .filter(pl.col(field).is_finite())
            )
            values = unique_records(values, ["game_id", "play_id"], "CFB modeled observation")
            if values.is_empty():
                return None, 0
            result = (values[field] > 0).mean() if reducer == "success" else values[field].mean() if reducer == "mean" else values[field].sum()
            return result, values.height
        if numerator in {"win", "points", "points_allowed"}:
            values = []
            for row in schedule.to_dicts():
                side = "home" if row["home_team_id"] == subject.id else "away"
                other = "away" if side == "home" else "home"
                points, allowed = row[f"{side}_score"], row[f"{other}_score"]
                if points is not None and allowed is not None:
                    values.append(float(points > allowed) if numerator == "win" else points if numerator == "points" else allowed)
            return (sum(values) / len(values), len(values)) if values else (None, 0)
        identifier = "athlete_id" if subject.type == "player" else "team_id"
        if not {"game_id", identifier, numerator} <= set(stats.columns):
            return None, 0
        selected = stats.filter(pl.col("game_id").is_in(games) & (pl.col(identifier) == subject.id))
        required = [numerator] + ([denominator] if denominator not in {None, "total", "games"} else [])
        if not set(required) <= set(selected.columns):
            return None, 0
        selected = unique_records(selected.drop_nulls(required), ["game_id", identifier], "CFB game statistic")
        if denominator not in {None, "total", "games"}:
            selected = selected.filter(pl.col(denominator) > 0)
        if selected.is_empty():
            return None, 0
        total = selected[numerator].sum()
        divisor = selected[denominator].sum() if denominator not in {None, "total"} else 1 if denominator == "total" else selected.height
        return (total / divisor, selected.height) if divisor and divisor > 0 else (None, 0)

    def analyze(self, request, datasets, manifests, supplemental=None, supplemental_manifests=None):
        started = perf_counter()
        selected = list(request.metrics or DEFAULTS.get(request.analysis_domain, DEFAULTS["results"]))
        requested_metrics = set(selected)
        subject = request.subject
        if subject is None or any(name not in METRICS or METRICS[name][1] != subject.type for name in selected):
            raise ValueError("Select compatible college-football team/player metrics")
        supplemental, supplemental_manifests = supplemental or {}, supplemental_manifests or {}
        windows = [("baseline", request.scope.baseline), ("comparison", request.scope.comparison)]
        source = "player_stats" if subject.type == "player" else "team_stats"
        used = list(manifests.values()) + [m for group in supplemental_manifests.values() for m in group.values()]
        ids = list(dict.fromkeys(item.manifest_id for item in used))
        parameters = request.model_dump(mode="json")
        execution_id = stable_id("execution", parameters)
        aggregates, gaps, evidence = [], [], []
        model_gaps = []
        schedules = {name: self.window(datasets[window.season], window, request) for name, window in windows}
        context_frames = {window.season: context_frame(supplemental.get("recorded_plays", {}).get(window.season, pl.DataFrame()),
            supplemental.get("enriched_plays", {}).get(window.season, pl.DataFrame())) for _, window in windows}
        supplemental = {**supplemental, "play_context": context_frames}
        supporting_context = []
        for metric, (_, subject_type, domain) in CONTEXT_LABELS.items():
            if metric not in selected and subject.type == subject_type and request.analysis_domain == domain and all(
                context_values(metric, schedules[name], context_frames[window.season], subject)[0] for name, window in windows):
                supporting_context.append(metric)
        selected += supporting_context
        context_coverage = {metric: {name: {"available": len(context_values(metric, schedules[name], context_frames[window.season], subject)[0]),
            "eligible": context_values(metric, schedules[name], context_frames[window.season], subject)[1]}
            for name, window in windows} for metric, (_, subject_type, domain) in CONTEXT_LABELS.items()
            if subject_type == subject.type and domain == request.analysis_domain}
        for metric in selected:
            metric_source = "play_context" if metric in CONTEXT_METRICS else "enriched_plays" if metric in ADVANCED else source
            frames = [supplemental.get(metric_source, {}).get(window.season, pl.DataFrame()) for _, window in windows]
            if metric in ADVANCED:
                versions = [
                    {*data["model_identity"].drop_nulls().to_list()} if "model_identity" in data.columns
                    and data["model_identity"].null_count() == 0 else set() for data in frames
                ]
                if not versions[0] or versions[0] != versions[1] or len(versions[0]) != 1:
                    gaps.append(metric)
                    model_gaps.append(metric)
                    continue
            values = [self.value(metric, schedules[name], data, subject) for (name, window), data in zip(windows, frames, strict=True)]
            (before, before_n), (after, after_n) = values
            if before is None or after is None:
                gaps.append(metric)
                continue
            rows_hash = sha({name: canonical_records(schedules[name]) for name, _ in windows})
            aggregates.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", {**parameters, "metric": metric, "rows": rows_hash}),
                    metric=metric,
                    label=METRICS[metric][0],
                    value=round(after - before, 6),
                    baseline_value=round(before, 6),
                    comparison_value=round(after, 6),
                    sample_size=after_n,
                    unit=METRICS[metric][5],
                    row_set_sha256=sha(
                        {
                            "schedules": rows_hash,
                            "source_rows": [canonical_records(data) for data in frames],
                        }
                    ),
                    dataset_manifest_ids=ids,
                    tool_execution_id=execution_id,
                    caveats=([
                        f"Baseline {before_n}/{context_values(metric, schedules['baseline'], frames[0], subject)[1]} and comparison "
                        f"{after_n}/{context_values(metric, schedules['comparison'], frames[1], subject)[1]} eligible plays have source-derived values.",
                        "Observed-play coverage only; missing catch spots are excluded, not zero. Lateral coordinates and alignments are not measured.",
                    ] if metric in CONTEXT_METRICS else (
                        [
                            f"Baseline {before_n} and comparison {after_n} qualifying processed plays; "
                            "not complete-game or opponent-adjusted estimates.",
                            "SportsDataverse modeled values; spread-free WPA measures game leverage, not isolated player contribution.",
                        ]
                        if metric in ADVANCED
                        else [
                            f"Baseline {before_n}/{schedules['baseline'].height} qualifying games; "
                            f"comparison {after_n}/{schedules['comparison'].height}.",
                            "Rates use summed numerators/denominators; totals depend on sample size.",
                        ]
                    )),
                    context={
                        "baseline_sample": before_n,
                        "comparison_sample": after_n,
                        "sample_definition": "Source-covered plays" if metric in CONTEXT_METRICS else "Metric-specific processed plays" if metric in ADVANCED else "Metric-specific recorded games",
                        "supporting_context": metric in supporting_context,
                        "play_context_coverage": context_coverage,
                        "provider_versions": sorted(versions[0]) if metric in ADVANCED else [],
                        "baseline_schools": self.schools(
                            schedules["baseline"], supplemental.get(source, {}).get(request.scope.baseline.season, pl.DataFrame()), subject
                        ),
                        "comparison_schools": self.schools(
                            schedules["comparison"], supplemental.get(source, {}).get(request.scope.comparison.season, pl.DataFrame()), subject
                        ),
                    },
                )
            )
        if not any(item.metric in requested_metrics for item in aggregates):
            if model_gaps:
                raise ValueError("No comparable advanced college-football metrics: model identity is absent or differs between windows. "
                                 "Re-prepare both windows with the same current model bundle.")
            raise ValueError("No comparable college-football metrics have attributed coverage in both windows")
        seasonal, seasonal_gaps = self.seasonal(request, datasets, supplemental, aggregates, source, subject, ids)
        for name, window in windows:
            stats = supplemental.get(source, {}).get(window.season, pl.DataFrame())
            scoring = supplemental.get("scoring_events", {}).get(window.season, pl.DataFrame())
            enriched = supplemental.get("enriched_plays", {}).get(window.season, pl.DataFrame())
            school_names = {
                row[f"{side}_team_id"]: row[f"{side}_team_name"] for row in schedules[name].to_dicts() for side in ("home", "away")
            }
            leaderboard = []
            if {"team_id", "scrimmage", "epa", "game_id", "play_id"} <= set(enriched.columns):
                covered = enriched.filter(pl.col("game_id").is_in(schedules[name]["game_id"].to_list()) & pl.col("scrimmage"))
                covered = covered.drop_nulls("epa").with_columns(pl.col("epa").cast(pl.Float64)).filter(pl.col("epa").is_finite())
                leaderboard = (
                    unique_records(covered, ["game_id", "play_id"], "CFB leaderboard play")
                    .group_by("team_id")
                    .agg(pl.col("epa").mean().alias("epa_per_play"), pl.len().alias("plays"), pl.col("game_id").n_unique().alias("games"))
                    .sort(["epa_per_play", "team_id"], descending=[True, False])
                    .to_dicts()
                )
                for team_row in leaderboard:
                    team_row["team_name"] = school_names.get(team_row["team_id"])
            for row in schedules[name].sort(["date", "game_id"], nulls_last=True).head(3).to_dicts():
                game = row["game_id"]
                game_stats = stats.filter(pl.col("game_id") == game).to_dicts() if "game_id" in stats.columns else []
                events = scoring.filter(pl.col("game_id") == game).to_dicts() if "game_id" in scoring.columns else []
                modeled = enriched.filter(pl.col("game_id") == game).to_dicts() if "game_id" in enriched.columns else []
                team_context = []
                if modeled:
                    team_context = json.loads(modeled[0].get("teams_json") or "[]")
                evidence.append(
                    PlayEvidence(
                        sport="cfb",
                        evidence_id=stable_id("evidence", {"game": game, "window": name, **parameters}),
                        season=window.season,
                        game_id=game,
                        play_id=0,
                        team=subject.id,
                        window=name,
                        evidence_role="typical",
                        description=f"{row['away_team_name']} {row['away_score']} at {row['home_team_name']} {row['home_score']}",
                        selection_reason="Chronological game context; not selected as proof of the direction of change.",
                        dataset_manifest_id=manifests[window.season].manifest_id,
                        tool_execution_id=execution_id,
                        visualization=PlayVisualization(
                            sport="cfb",
                            game_date=row["date"],
                            week=row.get("week"),
                            home_team_name=row["home_team_name"],
                            away_team_name=row["away_team_name"],
                            home_score=int(row["home_score"]) if row["home_score"] is not None else None,
                            away_score=int(row["away_score"]) if row["away_score"] is not None else None,
                            cfb_statistics={
                                "rows": game_stats,
                                "modeled_plays": modeled,
                                "teams": team_context,
                                "covered_team_epa": leaderboard,
                                "schools": {row["home_team_id"]: row["home_team_name"], row["away_team_id"]: row["away_team_name"]},
                            },
                            cfb_scoring_events=events,
                            source_packages=["schedules", source, "scoring_events"] + (["enriched_plays"] if modeled else []),
                        ),
                    )
                )
        selected_plays = select_plays(request, schedules, supplemental, supplemental_manifests,
                                      aggregates, execution_id, METRICS, {**ADVANCED, **CONTEXT_METRICS})
        if selected_plays:
            covered_windows = {item.window for item in selected_plays}
            evidence = selected_plays + [item for item in evidence if item.window not in covered_windows]
        executions = []
        if seasonal:
            seasonal_id = seasonal[0].tool_execution_id
            executions.append(ToolExecutionRecord(
                execution_id=seasonal_id, tool="analyze_season_trends",
                parameters={"seasons": list(request.scope.included_seasons), "metrics": [item.metric for item in aggregates]},
                started_at=datetime.now(UTC), duration_ms=0, result_sha256=sha([item.model_dump() for item in seasonal]),
                dataset_manifest_ids=ids))
        execution = ToolExecutionRecord(
            execution_id=execution_id,
            tool="compare_cfb_windows",
            parameters=parameters,
            started_at=datetime.now(UTC),
            duration_ms=round((perf_counter() - started) * 1000),
            result_sha256=sha([item.model_dump() for item in aggregates]),
            dataset_manifest_ids=ids,
        )
        labels = [f"Baseline {request.scope.baseline.season}", f"Comparison {request.scope.comparison.season}"]
        chart = ChartArtifact(
            chart_id=stable_id("chart", parameters),
            title="College-football metric comparison",
            specification=metric_row_comparison_spec(
                [
                    {"metric": item.label, "window": label, "value": value, "unit": item.unit}
                    for item in aggregates
                    for label, value in zip(labels, [item.baseline_value, item.comparison_value], strict=True)
                ],
                series_field="window",
                series_order=labels,
            ),
            evidence_ids=[item.evidence_id for item in aggregates],
        )
        if seasonal:
            # The metric chart plots every season of the range, not only its two endpoints.
            range_spec, range_evidence_ids = season_range_comparison_spec(
                aggregates, seasonal, {season: str(season) for season in request.scope.included_seasons},
                request.scope.baseline.season, request.scope.comparison.season)
            chart = chart.model_copy(update={"chart_id": stable_id("chart", {**parameters, "view": "season-range-comparison"}),
                                             "title": "College-football season-by-season comparison",
                                             "specification": range_spec, "evidence_ids": range_evidence_ids})
        caveats = [
            "Play examples are selected from covered, attributed plays in each window; "
            "box-score aggregates retain their own full-sample denominators. "
            "A play example is illustrative, not causal proof. Game-only context is retained when no eligible play evidence is available.",
            "College-football comparisons are descriptive and not adjusted for opponent strength or FBS/FCS schedule composition.",
            "Conference membership changes and transfers can change the sample; use recorded game identities, not present-day affiliations.",
            "No recruiting impact, tracking locations, or unrecorded formations are inferred. "
            "Advanced play values are explicitly model-derived, not observed measurements.",
        ]
        if gaps:
            caveats.append("Metrics lacking coverage in both windows: " + ", ".join(gaps))
        charts = [chart]
        primary = next((item for item in aggregates if item.metric in requested_metrics), aggregates[0])
        trend_rows = [{"season": item.context["season"], "value": item.value, "series": primary.label}
                      for item in seasonal if item.metric == f"seasonal_{primary.metric}"]
        if len(trend_rows) > 2:
            charts.append(ChartArtifact(
                chart_id=stable_id("chart", {**parameters, "view": "season-trend", "metric": primary.metric}),
                title=f"Season-by-season {primary.label}",
                specification={"$schema": "https://vega.github.io/schema/vega-lite/v5.json", "data": {"values": trend_rows},
                               "mark": {"type": "line", "point": True},
                               "encoding": {"x": {"field": "season", "type": "ordinal", "sort": "ascending"},
                                            "y": {"field": "value", "type": "quantitative", "axis": {"title": primary.label}},
                                            "color": {"field": "series", "type": "nominal", "legend": None},
                                            "tooltip": [{"field": "season", "type": "ordinal", "title": "Season"},
                                                        {"field": "value", "type": "quantitative", "title": primary.label}]}},
                evidence_ids=[item.evidence_id for item in seasonal if item.metric == f"seasonal_{primary.metric}"]))
        if seasonal_gaps:
            caveats.append("Seasons without usable recorded coverage for a metric are gaps, not zero: " + "; ".join(seasonal_gaps))
        absent = sorted(set(request.scope.included_seasons) - set(datasets))
        if absent:
            caveats.append(f"No verified player-season observations for {absent}; these intermediate seasons were not treated as zero.")
        for item in used:
            if item.dataset == "recorded_plays":
                caveats.append(f"Recorded play context {item.season}: {item.coverage.get('completed_matches', 0)}/"
                    f"{item.coverage.get('expected_matches', 0)} source games acquired. Air/YAC coverage counts refer to acquired plays, not missing games.")
            if item.dataset == "enriched_plays":
                caveats.append(
                    f"{item.partition_key} {item.season}: {item.coverage.get('completed_matches', 0)}/"
                    f"{item.coverage.get('expected_matches', 0)} games enriched; "
                    f"{item.coverage.get('complete_play_games', 0)} match the full source play count. "
                    "Models are not independently validated here for FBS/FCS parity."
                )
            if item.coverage.get("completed_matches", 0) < item.coverage.get("expected_matches", 0):
                caveats.append(
                    f"{item.partition_key} {item.season}: {item.coverage.get('completed_matches', 0)}/"
                    f"{item.coverage.get('expected_matches', 0)} game summaries retrieved."
                )
        schedule_context = []
        if subject.type == "team" and supplemental.get("opponent_games"):
            schedule_context = schedule_adjusted_evidence(
                schedules, {name: window.season for name, window in windows}, supplemental["opponent_games"],
                supplemental.get("team_stats", {}), str(subject.id), ids, execution_id, request.analysis_domain)
            if schedule_context:
                caveats.append("Schedule-adjusted figures compare each game with what that opponent usually allows or scores "
                               "in its other games; they are schedule context, not opponent-adjusted ratings.")
        league_context = []
        if subject.type == "team" and supplemental.get("cfbd_team_games"):
            league_context = league_evidence(
                supplemental["cfbd_team_games"], dict(windows), request.scope.season_type,
                request.scope.comparison_design == "week_ranges", str(subject.id), request.analysis_domain, ids, execution_id)
            if league_context:
                caveats.append("cfbd_* figures and their ranks use the CFBD-derived SportsDataverse season file and its own EPA "
                               "model; they are national context and are never combined with the app's ESPN-derived EPA.")
        box_context = []
        if subject.type == "team" and supplemental.get("cfb_league_games"):
            box_context = box_league_evidence(
                supplemental["cfb_league_games"], dict(windows), request.scope.season_type,
                request.scope.comparison_design == "week_ranges", str(subject.id), aggregates, ids, execution_id)
            if box_context:
                caveats.append("FBS and conference ranks come from the national schedule and ESPN box-score files, which "
                               "cover every FBS game; no other school's game details are downloaded.")
        return CFBResult([*aggregates, *seasonal, *schedule_context, *league_context, *box_context], evidence, charts,
                         [execution, *executions],
                         list(dict.fromkeys(caveats)))

    def seasonal(self, request, datasets, supplemental, aggregates, source, subject, ids):
        """Measure every season of a season range with the endpoints' own definitions, so middle seasons are shown."""
        if request.scope.comparison_design != "full_seasons" or len(request.scope.included_seasons) < 3:
            return [], []  # a two-season range has no middle season to show
        output, gaps = [], []
        execution_id = stable_id("execution", {"tool": "analyze_season_trends", "scope": request.scope.model_dump(mode="json"),
                                               "subject": subject.model_dump(mode="json")})
        for season in request.scope.included_seasons:
            if season not in datasets:
                gaps.append(f"{season}: no schedule")
                continue
            schedule = self.window(datasets[season], request.scope.baseline.model_copy(update={"season": season}), request)
            for item in aggregates:
                endpoint = (item.baseline_value if season == request.scope.baseline.season
                            else item.comparison_value if season == request.scope.comparison.season else None)
                metric_source = "play_context" if item.metric in CONTEXT_METRICS else "enriched_plays" if item.metric in ADVANCED else source
                if metric_source == "play_context":
                    data = context_frame(supplemental.get("recorded_plays", {}).get(season, pl.DataFrame()),
                                         supplemental.get("enriched_plays", {}).get(season, pl.DataFrame()))
                else:
                    data = supplemental.get(metric_source, {}).get(season, pl.DataFrame())
                if item.metric in ADVANCED:
                    # Modeled values are comparable only under the provider version the endpoints used.
                    versions = ({*data["model_identity"].drop_nulls().to_list()}
                                if "model_identity" in data.columns and data["model_identity"].null_count() == 0 else set())
                    if versions != set(item.context.get("provider_versions") or []):
                        gaps.append(f"{season} · {item.label} (model version differs)")
                        continue
                value, count = self.value(item.metric, schedule, data, subject)
                if endpoint is not None:
                    value = endpoint
                    count = item.context["baseline_sample"] if season == request.scope.baseline.season else item.context["comparison_sample"]
                if value is None or not count:
                    gaps.append(f"{season} · {item.label}")
                    continue
                payload = {"execution": execution_id, "metric": item.metric, "season": season, "value": round(value, 6)}
                output.append(AggregateEvidence(
                    evidence_id=stable_id("evidence", payload), metric=f"seasonal_{item.metric}", label=f"{season} · {item.label}",
                    value=round(value, 6), unit=item.unit, sample_size=int(count), row_set_sha256=sha(payload),
                    dataset_manifest_ids=ids, tool_execution_id=execution_id,
                    context={"season": season, "metric": item.metric, "sample_definition": item.context.get("sample_definition")},
                    caveats=["Recorded per-season measurement with the endpoints' definition; not opponent-adjusted."]))
        return output, gaps

    @staticmethod
    def schools(schedule, stats, subject):
        identifiers = {subject.id}
        if subject.type == "player" and {"athlete_id", "team_id"} <= set(stats.columns):
            identifiers = set(stats.filter(pl.col("athlete_id") == subject.id)["team_id"].to_list())
        names = set()
        for row in schedule.to_dicts():
            for side in ("home", "away"):
                if row[f"{side}_team_id"] in identifiers and row[f"{side}_team_name"]:
                    names.add(row[f"{side}_team_name"])
        return sorted(names)
