"""Public NFL plugin entry point and investigation orchestration."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

import polars as pl

from sports_analyst.datasets.nfl_catalog import DATASET_MIN_SEASONS, REFERENCE_DATASETS, SUPPORTED_DATASETS
from sports_analyst.models import (
    AggregateEvidence,
    AnalysisOptions,
    AnalysisPlan,
    AnalysisRequest,
    ComparisonWindowOption,
    DatasetManifest,
    MetricDefinition,
    MetricOption,
    PlannedToolCall,
    PlayerOption,
    SplitDimensionOption,
    TeamOption,
    ToolDefinition,
    stable_id,
)
from sports_analyst.plugins.nfl_accounting import classified, phase_accounting
from sports_analyst.plugins.nfl_personnel import NFLPersonnelMixin
from sports_analyst.plugins.nfl_player import (
    DEFENSIVE_CREDIT_COLUMNS,
    DEFENSIVE_NAME_COLUMNS,
    PLAYER_DEFAULTS,
    PLAYER_METRICS,
    NFLPlayerAnalysisMixin,
    player_metric_definition,
    player_metric_options,
)
from sports_analyst.plugins.nfl_player_weeks import (
    normalize_player_weeks,
)
from sports_analyst.plugins.nfl_presentation import NFLPresentationMixin
from sports_analyst.plugins.nfl_shared import (
    DEFAULT_METRICS,
    DEFAULT_METRICS_BY_DOMAIN,
    DEFAULT_SPLITS,
    DEFAULT_SPLITS_BY_DOMAIN,
    HIGHER_IS_BETTER,
    LATEST_SYNCABLE_SEASON,
    METRIC_DOMAINS,
    METRIC_FORMULAS,
    METRIC_INTERPRETATIONS,
    METRIC_METADATA,
    METRICS,
    NFL_TEAMS,
    PARTICIPATION_FALLBACK_SPLITS,
    PARTICIPATION_SPLITS,
    SPLIT_COLUMNS,
    SPLIT_DIMENSIONS,
    TEAM_ALIASES,
    TOOL_INPUT_SCHEMAS,
    NFLAnalysisResult,
    _decomposition,
    _execution_record,
    _first_column,
    _game_bootstrap,
    _metric_value,
    _opponent_adjusted_epa,
    _scope_plays,
    _sha,
    attach_participation_splits,
    with_definition,
)
from sports_analyst.plugins.nfl_supplemental import NFLSupplementalMixin
from sports_analyst.plugins.nfl_trends import NFLTrendMixin

PBP_ANALYSIS_COLUMNS = {
    "season",
    "season_type",
    "week",
    "game_id",
    "play_id",
    "desc",
    "posteam",
    "defteam",
    "home_team",
    "away_team",
    "qtr",
    "game_clock",
    "time",
    "down",
    "ydstogo",
    "yardline_100",
    "posteam_score",
    "defteam_score",
    "posteam_timeouts_remaining",
    "defteam_timeouts_remaining",
    "score_differential",
    "goal_to_go",
    "play_type",
    "qb_dropback",
    "rush_attempt",
    "qb_kneel",
    "qb_spike",
    "epa",
    "success",
    "cpoe",
    "yards_gained",
    "sack",
    "interception",
    "fumble",
    "fumble_lost",
    "complete_pass",
    "air_yards",
    "yards_after_catch",
    "touchdown",
    "penalty",
    "first_down",
    "wp",
    "wpa",
    "shotgun",
    "no_huddle",
    "offense_personnel",
    "offense_formation",
    "pass_length",
    "pass_location",
    "run_location",
    "run_gap",
    "passer_player_id",
    "passer_player_name",
    "receiver_player_id",
    "receiver_player_name",
    "rusher_player_id",
    "rusher_player_name",
    "return_yards",
    "return_team",
    "interception_player_name",
    # Defenders credited on the play, for the play viewer's "made the play" line.
    "sack_player_name",
    "half_sack_1_player_name",
    "half_sack_2_player_name",
    "qb_hit_1_player_name",
    "qb_hit_2_player_name",
    "pass_defense_1_player_name",
    "pass_defense_2_player_name",
    "tackle_for_loss_1_player_name",
    "tackle_for_loss_2_player_name",
    "forced_fumble_player_1_player_name",
    "forced_fumble_player_1_team",
    "forced_fumble_player_2_player_name",
    "forced_fumble_player_2_team",
    "solo_tackle_1_player_name",
    "solo_tackle_1_team",
    "solo_tackle_2_player_name",
    "solo_tackle_2_team",
    "tackle_with_assist_1_player_name",
    "tackle_with_assist_1_team",
    "tackle_with_assist_2_player_name",
    "tackle_with_assist_2_team",
    "assist_tackle_1_player_name",
    "assist_tackle_1_team",
    "assist_tackle_2_player_name",
    "assist_tackle_2_team",
    "fumble_recovery_1_team",
    "fumble_recovery_1_yards",
    "fumble_recovery_1_player_name",
    "td_team",
    "fixed_drive",
    "drive",
    "drive_play_count",
    "drive_time_of_possession",
    "drive_first_downs",
}

ROSTER_DATASETS = {"rosters", "weekly_rosters", "injuries", "snap_counts", "player_stats", "depth_charts", "players"}
DOMAIN_DATASETS = {
    "passing": {"nextgen_passing", "nextgen_receiving", "pfr_passing", "pfr_receiving"},
    "rushing": {"nextgen_rushing", "pfr_rushing"},
    "offense": {"nextgen_passing", "nextgen_receiving", "nextgen_rushing", "pfr_passing", "pfr_rushing", "pfr_receiving"},
    "quarterback": {"nextgen_passing", "pfr_passing"},
    "receiving": {"nextgen_receiving", "pfr_receiving"},
    "running": {"nextgen_rushing", "pfr_rushing"},
    "defense": {"pfr_defense"},
    "defender": {"pfr_defense", "participation"},
}
# Offense-only tools: they describe the team's own passers, receivers and ball carriers.
OFFENSE_ONLY_TOOLS = {
    "compare_player_usage",
    "analyze_qb_receiver_pairs",
    "join_nextgen_passing_metrics",
    "join_nextgen_receiving_metrics",
    "join_nextgen_rushing_metrics",
}


PLAYER_RESULT_LIMIT = 10_000
# Weekly player-stat columns that show a player recorded defensive activity.
DEFENDER_ACTIVITY = ("def_tackles_solo", "def_tackle_assists", "def_sacks", "def_qb_hits", "def_pass_defended", "def_interceptions")


class NFLPlugin(NFLPlayerAnalysisMixin, NFLTrendMixin, NFLPersonnelMixin, NFLSupplementalMixin, NFLPresentationMixin):
    """Compose NFL planning, deterministic analysis tools, and presentation artifacts."""

    sport_id = "nfl"
    display_name = "NFL"

    def required_play_by_play_columns(self, request: AnalysisRequest) -> set[str]:
        del request
        # Defensive credit identifiers attribute sacks, hits, breakups and tackles to a defender.
        return set(PBP_ANALYSIS_COLUMNS) | {column for columns in DEFENSIVE_CREDIT_COLUMNS.values() for column in columns}

    def required_supplemental_datasets(self, request: AnalysisRequest) -> set[str]:
        question = request.question.lower()
        # Depth charts and snap counts project the play tablet's lineup when participation is not published yet.
        selected = {"schedules", "participation", "ftn_charting", "players", "depth_charts", "snap_counts",
                    *DOMAIN_DATASETS[request.analysis_domain]}
        if request.subject and request.subject.type == "player":
            selected.update(ROSTER_DATASETS)
        roster_terms = {
            "player",
            "receiver",
            "quarterback",
            "roster",
            "injur",
            "availability",
            "starter",
            "snap",
            "lineup",
            "continuity",
            "personnel",
            "position group",
            "target share",
            "usage",
        }
        if any(term in question for term in roster_terms):
            selected.update(ROSTER_DATASETS)
        return selected

    def tools(self) -> list[ToolDefinition]:
        tools = [
            ToolDefinition(name="get_analysis_options", description="Return valid teams, datasets, metrics, splits, and comparison windows."),
            ToolDefinition(name="validate_analysis_scope", description="Validate entities, windows, fields, and sample requirements."),
            ToolDefinition(name="compare_time_windows", description="Compare versioned metrics across arbitrary season/week windows."),
            ToolDefinition(name="analyze_season_trends", description="Measure every season in an inclusive full-season range."),
            ToolDefinition(name="analyze_weekly_trends", description="Measure week-level trends and uncertainty within each window."),
            ToolDefinition(name="rank_game_outliers", description="Rank games that most exceeded or trailed the baseline expectation."),
            ToolDefinition(name="benchmark_against_league", description="Calculate league ranks and percentiles for requested metrics."),
            ToolDefinition(name="analyze_situational_split", description="Compare performance across a registered situational dimension."),
            ToolDefinition(name="find_representative_plays", description="Return supporting and counterexample plays for a diagnosis."),
            ToolDefinition(name="explain_metric", description="Return a metric definition, formula, qualifying rules, and limitations."),
            ToolDefinition(name="decompose_metric_change", description="Separate metric changes into mix and within-group performance."),
            ToolDefinition(name="account_offensive_epa_change", description="Reconcile exclusive passing, rushing, sack and turnover "
                           "contributions to the change in EPA/play, or EPA/play allowed for a defense."),
            ToolDefinition(name="adjust_for_opponents", description="Compare raw performance with leave-one-game-out opponent context."),
            ToolDefinition(name="analyze_game_state", description="Analyze performance while leading, tied, and trailing."),
            ToolDefinition(name="compare_play_mix", description="Measure changes in formation, personnel, tempo, and situational shares."),
            ToolDefinition(name="identify_change_points", description="Find descriptive week boundaries with the largest sustained shift."),
            ToolDefinition(name="resolve_player", description="Resolve a player name or identifier from synced play and roster data."),
            ToolDefinition(
                name="compare_player_windows", description="Compare quarterback, receiving, or rushing metrics for one selected player."
            ),
            ToolDefinition(
                name="compare_player_published_stats",
                description="Compare compatible synced weekly player, Next Gen, and PFR statistics for one selected player.",
            ),
            ToolDefinition(name="analyze_player_trends", description="Measure a selected player's season-by-season performance trajectory."),
            ToolDefinition(
                name="analyze_player_weekly_trends",
                description="Measure a selected player's weekly stability within each window.",
            ),
            ToolDefinition(
                name="rank_player_game_outliers",
                description="Identify games that most strongly shaped a player's comparison window.",
            ),
            ToolDefinition(name="find_player_representative_plays", description="Return source plays attributed to the selected player."),
            ToolDefinition(
                name="build_player_week_dataset",
                description="Normalize rosters, injuries, snap counts, and play participants to one player-week grain.",
            ),
            ToolDefinition(name="get_roster_context", description="Compare roster composition by position across windows."),
            ToolDefinition(name="analyze_starter_availability", description="Summarize injured, inactive, and limited-player availability."),
            ToolDefinition(
                name="compare_player_usage",
                description="Compare target, carry, dropback, opportunity, and snap-normalized player usage across windows.",
            ),
            ToolDefinition(
                name="analyze_position_group_availability", description="Estimate snap-weighted recorded availability by position group."
            ),
            ToolDefinition(
                name="analyze_lineup_continuity",
                description="Measure returning snap share and snap-distribution similarity overall and by position group.",
            ),
            ToolDefinition(name="decompose_lineup_continuity", description="Attribute comparison-window lineup turnover to position groups."),
            ToolDefinition(name="analyze_qb_receiver_pairs", description="Compare quarterback-receiver volume and efficiency."),
            ToolDefinition(name="summarize_injured_or_inactive_players", description="Rank players most frequently listed unavailable."),
            ToolDefinition(name="join_nextgen_passing_metrics", description="Compare synced Next Gen Stats passing measurements."),
            ToolDefinition(
                name="join_nextgen_receiving_metrics",
                description="Compare receiving separation, cushion, and YAC-over-expectation.",
            ),
            ToolDefinition(name="join_nextgen_rushing_metrics", description="Compare rushing efficiency and yards over expectation."),
            ToolDefinition(
                name="join_participation_context",
                description="Measure play-level personnel, pressure, coverage, and recorded lineup participation.",
            ),
            ToolDefinition(name="join_depth_chart_context", description="Compare first-unit depth-chart availability and continuity."),
            ToolDefinition(name="join_ftn_charting", description="Compare motion, play action, RPO, pressure, and charted outcome rates."),
            ToolDefinition(
                name="join_pfr_advanced_stats",
                description="Compare PFR passing, rushing, receiving, and defensive advanced metrics.",
            ),
            ToolDefinition(name="join_schedule_context", description="Add opponent, location, scoring-margin, and schedule context."),
            ToolDefinition(name="compare_passing_efficiency", description="Compatibility alias for compare_time_windows."),
            ToolDefinition(name="decompose_situational_splits", description="Compatibility alias for decompose_metric_change."),
            ToolDefinition(name="rank_representative_plays", description="Compatibility alias for find_representative_plays."),
            ToolDefinition(name="query_play_by_play", description="Run constrained read-only SQL against registered play-by-play views."),
        ]
        return [tool.model_copy(update={"input_schema": TOOL_INPUT_SCHEMAS.get(tool.name, tool.input_schema)}) for tool in tools]

    def analysis_options(self, manifests: list[DatasetManifest], teams: pl.DataFrame | None = None) -> AnalysisOptions:
        play_by_play_manifests = [
            manifest for manifest in manifests if manifest.dataset == "play_by_play" and manifest.season > 0
        ]
        available_seasons = sorted({manifest.season for manifest in play_by_play_manifests})

        def seasons_with(required: set[str]) -> list[int]:
            return sorted(
                manifest.season
                for manifest in play_by_play_manifests
                if required <= set(manifest.columns)
            )

        metrics = [
                      MetricOption(
                          value=value,
                          label=METRICS[value][1],
                          category=METRIC_METADATA[value][0],
                          description=METRIC_METADATA[value][1],
                          analysis_domain=METRIC_DOMAINS[value],
                          available_seasons=seasons_with(METRIC_METADATA[value][2]),
                      )
                      for value in METRICS
                  ] + player_metric_options(seasons_with)
        participation_seasons = {
            manifest.season: set(manifest.columns)
            for manifest in manifests
            if manifest.dataset == "participation" and manifest.season > 0
        }
        def split_seasons(value: str, required: set[str]) -> list[int]:
            charted = {season for season, columns in participation_seasons.items() if required <= columns}
            if value in PARTICIPATION_SPLITS:
                return sorted(charted)
            if value in PARTICIPATION_FALLBACK_SPLITS:
                # Participation only helps where the season's play-by-play is synced too.
                return sorted(set(seasons_with(required)) | (charted & set(available_seasons)))
            return seasons_with(required)

        splits = [
            SplitDimensionOption(
                value=value,
                label=metadata[0],
                description=metadata[1],
                available_seasons=split_seasons(value, metadata[2]),
            )
            for value, metadata in SPLIT_DIMENSIONS.items()
        ]
        team_options = [TeamOption(value=code, label=label) for code, label in NFL_TEAMS.items()]
        if teams is not None and not teams.is_empty():
            code_column = _first_column(teams, "team_abbr", "team", "abbr")
            name_column = _first_column(teams, "team_name", "team_nick", "team_full_name", "name")
            if code_column and name_column:
                rows = teams.select(code_column, name_column).drop_nulls().unique().sort(code_column).iter_rows(named=True)
                loaded = [TeamOption(value=str(row[code_column]), label=str(row[name_column])) for row in rows]
                if loaded:
                    team_options = loaded
        return AnalysisOptions(
            data_setup={
                "label": "Football essentials",
                "description": "Compare teams and players with recorded plays, game context, and player statistics.",
                "required_datasets": ["play_by_play"],
                "recommended_datasets": ["schedules", "player_stats", "rosters"],
                "descriptions": {"play_by_play": "Recorded plays and their outcomes.", "schedules": "Dates, opponents, and game context.",
                                 "player_stats": "Player season and weekly production.", "rosters": "Player names, positions, and teams."},
            },
            sport=self.sport_id,
            teams=team_options,
            available_seasons=available_seasons,
            syncable_seasons=list(range(LATEST_SYNCABLE_SEASON, 1998, -1)),
            metrics=metrics,
            default_metrics=DEFAULT_METRICS,
            analysis_domains=[
                {
                    "value": "passing",
                    "label": "Passing",
                    "description": "Team quarterback dropbacks and passing outcomes.",
                    "subject_type": "team",
                },
                {
                    "value": "rushing",
                    "label": "Rushing",
                    "description": "Team rushing attempts excluding kneels and spikes.",
                    "subject_type": "team",
                },
                {
                    "value": "offense",
                    "label": "Overall offense",
                    "description": "Team rushing attempts and quarterback dropbacks together.",
                    "subject_type": "team",
                },
                {
                    "value": "defense",
                    "label": "Defense",
                    "description": "Opponent dropbacks and rushes against the team's defense.",
                    "subject_type": "team",
                },
                {
                    "value": "quarterback",
                    "label": "Quarterback",
                    "description": "Passing efficiency and outcomes attributed to one quarterback.",
                    "subject_type": "player",
                },
                {
                    "value": "receiving",
                    "label": "Receiving",
                    "description": "Targets, efficiency, and production attributed to one receiver.",
                    "subject_type": "player",
                },
                {
                    "value": "running",
                    "label": "Rushing",
                    "description": "Carries, efficiency, and production attributed to one ball carrier.",
                    "subject_type": "player",
                },
                {
                    "value": "defender",
                    "label": "Defense",
                    "description": "Snaps, sacks, hits, breakups and tackles for one defender, per snap on the field.",
                    "subject_type": "player",
                },
            ],
            default_metrics_by_domain={**DEFAULT_METRICS_BY_DOMAIN, **PLAYER_DEFAULTS},
            split_dimensions=splits,
            comparison_windows=[
                ComparisonWindowOption(
                    value="full_seasons",
                    label="Season range",
                    description="Every season from the first through the last, each shown in the trend.",
                ),
                ComparisonWindowOption(value="week_ranges", label="Week ranges", description="Compare two sets of weeks, such as weeks 1 to 9 and 10 to 18."),
                ComparisonWindowOption(
                    value="before_after",
                    label="Before vs. after",
                    description="Split one season around a selected week.",
                ),
                ComparisonWindowOption(
                    value="head_to_head",
                    label="Head-to-head",
                    description="Compare two teams or two players over the same season or seasons.",
                ),
            ],
            syncable_datasets=list(SUPPORTED_DATASETS),
            dataset_min_seasons={
                dataset: None if dataset in REFERENCE_DATASETS else DATASET_MIN_SEASONS[dataset] for dataset in SUPPORTED_DATASETS
            },
            subject_types=[{"value": "team", "label": "Team"}, {"value": "player", "label": "Player"}],
        )

    def explain_metric(self, metric: str) -> MetricDefinition:
        normalized = metric.strip().lower()
        if normalized in PLAYER_METRICS:
            return player_metric_definition(normalized)
        if normalized not in METRICS:
            raise ValueError(f"unsupported metric {metric!r}")
        category, description, _required = METRIC_METADATA[normalized]
        return MetricDefinition(
            value=normalized,
            label=METRICS[normalized][1],
            category=category,
            description=with_definition(description),
            formula=METRIC_FORMULAS[normalized],
            qualifying_plays={
                "passing": "Team quarterback dropbacks in the periods you chose.",
                "rushing": "Team rushing attempts in the periods you chose, leaving out kneels and spikes.",
                "offense": "Team dropbacks and rushing attempts in the periods you chose, leaving out kneels and spikes.",
                "defense": "Opponent dropbacks and rushing attempts in the periods you chose, leaving out kneels and spikes.",
            }[METRIC_DOMAINS[normalized]],
            interpretation=METRIC_INTERPRETATIONS[normalized],
            higher_is_better=HIGHER_IS_BETTER[normalized],
            limitations=[
                "Plays without the needed data are left out, not counted as zero.",
                "It shows what happened, not why.",
            ],
        )

    def resolve_players(self, query: str, sources: Iterable[tuple[int, pl.DataFrame]]) -> list[PlayerOption]:
        token = query.strip().lower()
        players: dict[str, dict[str, Any]] = {}
        for season, frame in sources:
            candidates = [
                ("gsis_id", "full_name", "team", "position"),
                ("gsis_id", "display_name", "latest_team", "position"),
                ("player_id", "player_name", "recent_team", "position"),
                ("passer_player_id", "passer_player_name", "posteam", None),
                ("receiver_player_id", "receiver_player_name", "posteam", None),
                ("rusher_player_id", "rusher_player_name", "posteam", None),
                *((column, name, "defteam", None) for column, name in DEFENSIVE_NAME_COLUMNS.items()),
            ]
            for id_column, name_column, team_column, position_column in candidates:
                if id_column not in frame.columns or name_column not in frame.columns:
                    continue
                selected_columns = [id_column, name_column]
                selected_columns.extend(column for column in (team_column, position_column) if column and column in frame.columns)
                activity_columns = [
                    column for column in ("attempts", "targets", "carries", *DEFENDER_ACTIVITY) if column in frame.columns
                ]

                def recorded(columns, present=activity_columns):
                    # Any positive value; missing and NaN values are not activity.
                    values = [pl.col(column).cast(pl.Float64) for column in columns if column in present]
                    return pl.any_horizontal([pl.lit(False), *((value > 0) & value.is_not_nan() for value in values)]).fill_null(False)

                # Weekly rows become activity flags, so a player's games collapse to a few rows.
                flags = [recorded(activity_columns).alias("__active"), recorded(DEFENDER_ACTIVITY).alias("__defender"),
                         *(recorded([column]).alias(f"__{column}") for column in ("attempts", "targets", "carries"))]
                for row in (frame.select(*selected_columns, *flags).drop_nulls([id_column, name_column])
                            .unique(maintain_order=True).iter_rows(named=True)):
                    player_id, name = str(row[id_column]), str(row[name_column])
                    record = players.setdefault(
                        player_id,
                        {
                            "player_id": player_id,
                            "name": name,
                            "aliases": set(),
                            "teams": set(),
                            "positions": set(),
                            "activity_seasons": set(),
                            "listed_seasons": set(),
                            "domain_seasons": {"quarterback": set(), "receiving": set(), "running": set(), "defender": set()},
                        },
                    )
                    record["aliases"].add(name)
                    if " " in name and " " not in record["name"]:
                        record["name"] = name
                    if team_column and row.get(team_column):
                        record["teams"].add(str(row[team_column]))
                    if position_column and row.get(position_column):
                        record["positions"].add(str(row[position_column]))
                    if season:
                        record["listed_seasons"].add(season)
                        role_attribution = id_column in {
                            "passer_player_id",
                            "receiver_player_id",
                            "rusher_player_id",
                        } or id_column in DEFENSIVE_NAME_COLUMNS
                        if role_attribution or row["__active"]:
                            record["activity_seasons"].add(season)
                        role_domain = {
                            "passer_player_id": "quarterback",
                            "receiver_player_id": "receiving",
                            "rusher_player_id": "running",
                        }.get(id_column)
                        if id_column in DEFENSIVE_NAME_COLUMNS:
                            role_domain = "defender"
                        if role_domain:
                            record["domain_seasons"][role_domain].add(season)
                        if row["__defender"]:
                            record["domain_seasons"]["defender"].add(season)
                        if row["__attempts"]:
                            record["domain_seasons"]["quarterback"].add(season)
                        if row["__targets"]:
                            record["domain_seasons"]["receiving"].add(season)
                        if row["__carries"]:
                            record["domain_seasons"]["running"].add(season)
        # noinspection bad-argument-type
        matches = [
            PlayerOption(
                player_id=record["player_id"],
                name=record["name"],
                teams=sorted(record["teams"]),
                positions=sorted(record["positions"]),
                seasons=sorted(record["activity_seasons"] or record["listed_seasons"]),
                seasons_by_domain={domain: sorted(seasons) for domain, seasons in record["domain_seasons"].items()},
            )
            for record in players.values()
            if not token
               or token in record["player_id"].lower()
               or any(token in alias.lower() for alias in record["aliases"])
        ]
        # Keep the most recently active players when the directory exceeds the limit; an alphabetical cut
        # would hide everyone late in the alphabet, active stars included.
        recent = sorted(matches, key=lambda item: (-max(item.seasons, default=0), item.name, item.player_id))[:PLAYER_RESULT_LIMIT]
        return sorted(recent, key=lambda item: (item.name, item.player_id))

    def resolve_team(self, team: str) -> str:
        token = team.strip().upper()
        resolved = TEAM_ALIASES.get(token, token)
        if not 2 <= len(resolved) <= 3:
            raise ValueError(f"could not resolve NFL team {team!r}")
        return resolved

    def default_plan(self, request: AnalysisRequest) -> AnalysisPlan:
        if request.subject and request.subject.type == "player":
            calls = [
                PlannedToolCall(
                    tool="validate_analysis_scope",
                    arguments={"subject": request.subject.model_dump()},
                    purpose="Validate player identity, windows, and attributed-play coverage.",
                ),
                PlannedToolCall(
                    tool="compare_player_windows",
                    arguments={"domain": request.analysis_domain, "metrics": request.metrics},
                    purpose="Compare the selected player's performance across windows.",
                ),
                PlannedToolCall(
                    tool="analyze_player_trends",
                    arguments={"domain": request.analysis_domain},
                    purpose="Measure whether the player's change was sustained across seasons.",
                ),
                PlannedToolCall(
                    tool="analyze_player_weekly_trends",
                    arguments={"domain": request.analysis_domain, "metric": request.metrics[0] if request.metrics else None},
                    purpose="Determine whether the player's full-season change was sustained across weeks.",
                ),
                PlannedToolCall(
                    tool="rank_player_game_outliers",
                    arguments={"domain": request.analysis_domain, "metric": request.metrics[0] if request.metrics else None},
                    purpose="Identify games that most strongly shaped the comparison-season result.",
                ),
                PlannedToolCall(
                    tool="find_player_representative_plays",
                    arguments={"player_id": request.subject.id},
                    purpose="Ground the analysis in plays attributed to the selected player.",
                ),
            ]
            if request.analysis_domain in {"quarterback", "defender"}:
                calls.insert(
                    2,
                    PlannedToolCall(
                        tool="compare_player_published_stats",
                        arguments={"player_id": request.subject.id},
                        purpose=f"Supplement play-derived results with compatible synced published "
                                f"{'defender' if request.analysis_domain == 'defender' else 'quarterback'} statistics.",
                    ),
                )
            payload = {
                "question": request.question,
                "scope": request.scope.model_dump(),
                "subject": request.subject.model_dump(),
                "calls": [item.model_dump() for item in calls],
            }
            return AnalysisPlan(plan_id=stable_id("plan", payload), question=request.question, scope=request.scope, calls=calls)
        default_metrics = DEFAULT_METRICS_BY_DOMAIN[request.analysis_domain]
        default_splits = DEFAULT_SPLITS_BY_DOMAIN.get(request.analysis_domain, DEFAULT_SPLITS)
        defense = request.analysis_domain == "defense"
        calls = [
            PlannedToolCall(
                tool="validate_analysis_scope",
                arguments={
                    "scope": request.scope.model_dump(),
                    "analysis_domain": request.analysis_domain,
                    "metrics": request.metrics,
                    "splits": request.splits,
                },
                purpose="Confirm that requested entities, windows, fields, and samples are valid.",
            ),
            PlannedToolCall(
                tool="compare_time_windows",
                arguments={
                    "metrics": request.metrics,
                    "analysis_domain": request.analysis_domain,
                    "splits": request.splits,
                    "baseline": request.scope.baseline.model_dump(),
                    "comparison": request.scope.comparison.model_dump(),
                },
                purpose="Measure the direction and size of the change.",
            ),
            PlannedToolCall(
                tool="analyze_season_trends" if request.scope.comparison_design == "full_seasons" else "analyze_weekly_trends",
                arguments={"metric": request.metrics[0] if request.metrics else default_metrics[0]},
                purpose=(
                    "Measure the trajectory across every season in the inclusive range."
                    if request.scope.comparison_design == "full_seasons"
                    else "Determine whether the change was sustained or concentrated in a few weeks."
                ),
            ),
            PlannedToolCall(
                tool="rank_game_outliers",
                arguments={"metric": request.metrics[0] if request.metrics else default_metrics[0]},
                purpose="Identify games that contributed most strongly to the comparison.",
            ),
            PlannedToolCall(
                tool="benchmark_against_league",
                arguments={"metrics": request.metrics or default_metrics},
                purpose="Place the team-level changes in league context.",
            ),
            PlannedToolCall(
                tool="decompose_metric_change",
                arguments={
                    "metric": request.metrics[0] if request.metrics else default_metrics[0],
                    "splits": request.splits or default_splits,
                },
                purpose="Separate situational mix changes from performance changes.",
            ),
            PlannedToolCall(
                tool="adjust_for_opponents",
                arguments={"metric": "epa_per_play_allowed" if defense else "epa_per_dropback"},
                purpose="Check whether opponent quality helps explain the result.",
            ),
            PlannedToolCall(
                tool="compare_play_mix",
                arguments={"splits": request.splits or default_splits},
                purpose=("Measure how the situations and looks the defense faced and used changed." if defense
                         else "Measure how the offense's situational and structural mix changed."),
            ),
            PlannedToolCall(
                tool="identify_change_points",
                arguments={"metric": request.metrics[0] if request.metrics else default_metrics[0]},
                purpose="Locate candidate week boundaries for sustained changes.",
            ),
            PlannedToolCall(
                tool="build_player_week_dataset",
                arguments={"team": request.scope.team},
                purpose="Normalize player identity, roster, injury, snap, and play-participation records by week.",
            ),
            PlannedToolCall(
                tool="compare_player_usage",
                arguments={"team": request.scope.team},
                purpose="Identify players whose involvement changed most.",
            ),
            PlannedToolCall(
                tool="analyze_qb_receiver_pairs",
                arguments={"team": request.scope.team},
                purpose="Measure changes in quarterback-receiver volume and efficiency.",
            ),
            PlannedToolCall(
                tool="analyze_starter_availability",
                arguments={"team": request.scope.team},
                purpose="Check whether recorded availability changed between windows when injury data is synced.",
            ),
            PlannedToolCall(
                tool="analyze_position_group_availability",
                arguments={"team": request.scope.team},
                purpose="Estimate how much expected participation was unavailable within each position group.",
            ),
            PlannedToolCall(
                tool="analyze_lineup_continuity",
                arguments={"team": request.scope.team},
                purpose="Measure returning snap share and lineup stability between the selected windows.",
            ),
            PlannedToolCall(
                tool="decompose_lineup_continuity",
                arguments={"team": request.scope.team},
                purpose="Identify which position groups account for the largest share of lineup turnover.",
            ),
            PlannedToolCall(
                tool="join_participation_context",
                arguments={"team": request.scope.team},
                purpose="Use recorded on-field players, personnel, pressure, route, and coverage context when available.",
            ),
            PlannedToolCall(
                tool="join_depth_chart_context",
                arguments={"team": request.scope.team},
                purpose="Compare listed first-unit availability and continuity when depth charts are synced.",
            ),
            PlannedToolCall(
                tool="join_ftn_charting",
                arguments={"team": request.scope.team},
                purpose="Compare charted motion, play action, RPO, pressure, and outcome rates when available.",
            ),
            PlannedToolCall(
                tool="join_nextgen_receiving_metrics",
                arguments={"team": request.scope.team},
                purpose="Add receiving separation and YAC-over-expectation context when available.",
            ),
            PlannedToolCall(
                tool="join_nextgen_rushing_metrics",
                arguments={"team": request.scope.team},
                purpose="Add rushing efficiency and yards-over-expectation context when available.",
            ),
            PlannedToolCall(
                tool="join_pfr_advanced_stats",
                arguments={"team": request.scope.team},
                purpose="Add published advanced passing, rushing, receiving, and defensive context when available.",
            ),
            PlannedToolCall(
                tool="find_representative_plays",
                arguments={},
                purpose="Ground the diagnosis in source plays and counterexamples.",
            ),
        ]
        required_datasets = self.required_supplemental_datasets(request)
        if request.analysis_domain in {"offense", "defense"}:
            calls.append(PlannedToolCall(tool="account_offensive_epa_change", arguments={},
                purpose="Reconcile exclusive phase contributions against the overall EPA/play change when recorded fields are complete."))
        tool_datasets = {
            "build_player_week_dataset": ROSTER_DATASETS | {"participation"},
            "compare_player_usage": {"player_stats", "snap_counts", "participation"},
            "analyze_qb_receiver_pairs": {"player_stats", "participation"},
            "analyze_starter_availability": {"injuries", "weekly_rosters"},
            "analyze_position_group_availability": ROSTER_DATASETS,
            "analyze_lineup_continuity": {"snap_counts", "participation"},
            "decompose_lineup_continuity": {"snap_counts", "participation"},
            "join_participation_context": {"participation"},
            "join_depth_chart_context": {"depth_charts"},
            "join_ftn_charting": {"ftn_charting"},
            "join_nextgen_receiving_metrics": {"nextgen_receiving"},
            "join_nextgen_rushing_metrics": {"nextgen_rushing"},
            "join_pfr_advanced_stats": {"pfr_passing", "pfr_rushing", "pfr_receiving", "pfr_defense"},
        }
        calls = [call for call in calls if call.tool not in tool_datasets or bool(tool_datasets[call.tool] & required_datasets)]
        if defense:
            calls = [call for call in calls if call.tool not in OFFENSE_ONLY_TOOLS]
        payload = {"question": request.question, "scope": request.scope.model_dump(), "calls": [item.model_dump() for item in calls]}
        return AnalysisPlan(plan_id=stable_id("plan", payload), question=request.question, scope=request.scope, calls=calls)

    def analyze(
            self,
            request: AnalysisRequest,
            datasets: dict[int, pl.DataFrame],
            manifests: dict[int, DatasetManifest],
            supplemental: dict[str, dict[int, pl.DataFrame]] | None = None,
            supplemental_manifests: dict[str, dict[int, DatasetManifest]] | None = None,
    ) -> NFLAnalysisResult:
        supplemental = supplemental or {}
        supplemental_manifests = supplemental_manifests or {}
        if request.subject and request.subject.type == "player":
            return self.analyze_player(request, datasets, manifests, supplemental, supplemental_manifests)
        team = self.resolve_team(request.scope.team)
        analysis_domain = request.analysis_domain
        seasons = request.scope.included_seasons
        endpoint_seasons = [request.scope.baseline_season, request.scope.comparison_season]
        missing = [season for season in seasons if season not in datasets]
        if missing:
            raise ValueError(f"missing synced seasons: {missing}")
        windows = [request.scope.baseline, request.scope.comparison]
        for window, frame in zip(windows, (datasets[endpoint_seasons[0]], datasets[endpoint_seasons[1]]), strict=True):
            if window.weeks != (1, 22) and "week" not in frame.columns:
                raise ValueError(f"season {window.season} does not contain the week field required for a custom window")
        defense = analysis_domain == "defense"
        participation_frames = supplemental.get("participation", {})
        baseline = attach_participation_splits(
            _scope_plays(datasets[endpoint_seasons[0]], team, request.scope.season_type, windows[0].weeks, analysis_domain),
            participation_frames.get(endpoint_seasons[0]),
        )
        comparison = attach_participation_splits(
            _scope_plays(datasets[endpoint_seasons[1]], team, request.scope.season_type, windows[1].weeks, analysis_domain),
            participation_frames.get(endpoint_seasons[1]),
        )
        if baseline.height < 30 or comparison.height < 30:
            raise ValueError(f"each comparison window requires at least 30 qualifying {analysis_domain} plays")
        season_frames = (
            {season: _scope_plays(datasets[season], team, request.scope.season_type, (1, 22), analysis_domain) for season in seasons}
            if request.scope.comparison_design == "full_seasons"
            else None
        )
        if season_frames:
            undersized = [season for season, frame in season_frames.items() if frame.height < 30]
            if undersized:
                raise ValueError(f"each season in a full-season range requires at least 30 qualifying {analysis_domain} plays: {undersized}")

        unknown_metrics = sorted(set(request.metrics) - set(METRICS))
        if unknown_metrics:
            raise ValueError(f"unsupported metrics: {unknown_metrics}")
        selected_metrics = request.metrics or DEFAULT_METRICS_BY_DOMAIN[analysis_domain]
        incompatible_metrics = sorted(metric for metric in selected_metrics if METRIC_DOMAINS[metric] != analysis_domain)
        if incompatible_metrics:
            raise ValueError(f"metrics are incompatible with the {analysis_domain} analysis domain: {incompatible_metrics}")
        unknown_splits = sorted(set(request.splits) - set(SPLIT_DIMENSIONS))
        if unknown_splits:
            raise ValueError(f"unsupported split dimensions: {unknown_splits}")
        selected_splits = request.splits or DEFAULT_SPLITS_BY_DOMAIN.get(analysis_domain, DEFAULT_SPLITS)

        selected_manifests = list({manifests[season].manifest_id: manifests[season] for season in seasons}.values())
        validation_parameters = {
            "team": team,
            "analysis_domain": analysis_domain,
            "windows": [window.model_dump() for window in windows],
            "metrics": selected_metrics,
            "splits": selected_splits,
            "minimum_window_sample": 30,
        }
        validation_id = stable_id("execution", {"tool": "validate_analysis_scope", **validation_parameters})
        validation_started_at, validation_started = datetime.now(UTC), perf_counter()
        validation_execution = _execution_record(
            "validate_analysis_scope",
            validation_id,
            validation_parameters,
            [],
            selected_manifests,
            validation_started_at,
            validation_started,
        )
        started_at = datetime.now(UTC)
        start = perf_counter()
        execution_id = stable_id(
            "execution",
            {
                "tool": "compare_time_windows",
                "team": team,
                "windows": [window.model_dump() for window in windows],
                "metrics": selected_metrics,
                "splits": selected_splits,
            },
        )
        aggregate: list[AggregateEvidence] = []
        for index, metric in enumerate(selected_metrics):
            source, label = METRICS[metric]
            base_value = _metric_value(baseline, source)
            comp_value = _metric_value(comparison, source)
            if base_value is None or comp_value is None:
                continue
            low, high = _game_bootstrap(comparison, source, seed=endpoint_seasons[1] * 100 + index)
            payload = {
                "metric": metric,
                "team": team,
                "windows": [window.model_dump() for window in windows],
                "baseline": base_value,
                "comparison": comp_value,
            }
            caveats = []
            if min(baseline.height, comparison.height) < 100:
                caveats.append("The qualifying sample is under 100 plays; interpret the change cautiously.")
            aggregate.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", payload),
                    metric=metric,
                    label=label,
                    value=round(comp_value - base_value, 6),
                    baseline_value=round(base_value, 6),
                    comparison_value=round(comp_value, 6),
                    unit="percentage_points" if metric == "cpoe" else "rate" if "rate" in metric else "per play",
                    sample_size=comparison.height,
                    context={"baseline_sample": baseline.height, "comparison_sample": comparison.height,
                             "sample_definition": "Qualifying play rows; per-metric non-null denominators may differ."},
                    confidence_low=round(low, 4) if low is not None else None,
                    confidence_high=round(high, 4) if high is not None else None,
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=[item.manifest_id for item in selected_manifests],
                    tool_execution_id=execution_id,
                    caveats=caveats,
                )
            )

        if not aggregate:
            raise ValueError(f"selected metrics are unavailable for the requested windows: {selected_metrics}")

        comparison_evidence = list(aggregate)
        comparison_execution = _execution_record(
            "compare_time_windows",
            execution_id,
            {
                "team": team,
                "baseline": windows[0].model_dump(),
                "comparison": windows[1].model_dump(),
                "metrics": selected_metrics,
            },
            comparison_evidence,
            selected_manifests,
            started_at,
            start,
        )
        executions = [validation_execution, comparison_execution]

        preferred_primary = {"passing": "epa_per_dropback", "rushing": "epa_per_rush", "offense": "epa_per_play",
                             "defense": "epa_per_play_allowed"}[analysis_domain]
        primary_metric = preferred_primary if preferred_primary in selected_metrics else selected_metrics[0]
        decomposition_parameters = {"metric": primary_metric, "splits": selected_splits}
        decomposition_id = stable_id("execution", {"tool": "decompose_metric_change", **decomposition_parameters})
        decomposition_started_at, decomposition_started = datetime.now(UTC), perf_counter()
        decomposition_evidence: list[AggregateEvidence] = []
        for split_name in (split for split in selected_splits if split != "score_state"):
            decomposition_evidence.extend(
                _decomposition(
                    baseline,
                    comparison,
                    SPLIT_COLUMNS[split_name],
                    selected_manifests,
                    decomposition_id,
                    split_name,
                    primary_metric,
                )
            )
        aggregate.extend(decomposition_evidence)
        executions.append(
            _execution_record(
                "decompose_metric_change",
                decomposition_id,
                decomposition_parameters,
                decomposition_evidence,
                selected_manifests,
                decomposition_started_at,
                decomposition_started,
            )
        )

        if "score_state" in selected_splits:
            game_state_parameters = {"metric": primary_metric, "split": "score_state"}
            game_state_id = stable_id("execution", {"tool": "analyze_game_state", **game_state_parameters})
            game_state_started_at, game_state_started = datetime.now(UTC), perf_counter()
            game_state_evidence = _decomposition(
                baseline,
                comparison,
                SPLIT_COLUMNS["score_state"],
                selected_manifests,
                game_state_id,
                "score_state",
                primary_metric,
            )
            aggregate.extend(game_state_evidence)
            executions.append(
                _execution_record(
                    "analyze_game_state",
                    game_state_id,
                    game_state_parameters,
                    game_state_evidence,
                    selected_manifests,
                    game_state_started_at,
                    game_state_started,
                )
            )

        scoped_download = any(item.partition_key for item in selected_manifests if item.dataset == "play_by_play")
        adjusted_values = [None, None] if scoped_download else [
            _opponent_adjusted_epa(datasets[season], frame, team, "defense" if defense else "offense")
            for season, frame in zip(endpoint_seasons, (baseline, comparison), strict=True)
        ]
        opponent_evidence: list[AggregateEvidence] = []
        adjusted_source = "epa_per_play_allowed" if defense else "epa_per_dropback"
        opponent_parameters = {"metric": adjusted_source, "windows": [window.model_dump() for window in windows]}
        opponent_id = stable_id("execution", {"tool": "adjust_for_opponents", **opponent_parameters})
        opponent_started_at, opponent_started = datetime.now(UTC), perf_counter()
        if adjusted_source in selected_metrics and all(value is not None for value in adjusted_values):
            base_adjusted, comp_adjusted = (float(value) for value in adjusted_values if value is not None)
            adjusted_metric = f"opponent_adjusted_{adjusted_source}"
            payload = {
                "metric": adjusted_metric,
                "team": team,
                "windows": [window.model_dump() for window in windows],
            }
            opponent_evidence.append(
                AggregateEvidence(
                    evidence_id=stable_id("evidence", {**payload, "values": [round(value, 4) for value in adjusted_values]}),
                    metric=adjusted_metric,
                    label="Opponent-adjusted EPA/play allowed" if defense else "Opponent-adjusted EPA/dropback",
                    value=round(comp_adjusted - base_adjusted, 4),
                    baseline_value=round(base_adjusted, 4),
                    comparison_value=round(comp_adjusted, 4),
                    unit="EPA/play allowed vs. what each opponent usually gains" if defense else "EPA/dropback above opponent baseline",
                    sample_size=comparison.height,
                    row_set_sha256=_sha(payload),
                    dataset_manifest_ids=[item.manifest_id for item in selected_manifests],
                    tool_execution_id=opponent_id,
                    caveats=[
                        "Each opponent's baseline is its offense against every other defense; negative values mean the defense "
                        "held opponents below their usual output."
                        if defense
                        else "Opponent baselines exclude the target game and require at least 30 other defensive dropbacks."
                    ],
                )
            )
        aggregate.extend(opponent_evidence)
        executions.append(
            _execution_record(
                "adjust_for_opponents",
                opponent_id,
                opponent_parameters,
                opponent_evidence,
                selected_manifests,
                opponent_started_at,
                opponent_started,
            )
        )

        if season_frames:
            trend_evidence, trend_execution = self._season_trends(
                season_frames, selected_metrics, selected_manifests, team, request.scope.season_type
            )
        else:
            trend_evidence, trend_execution = self._weekly_trends([baseline, comparison], windows, primary_metric, selected_manifests)
        aggregate.extend(trend_evidence)
        executions.append(trend_execution)

        outlier_evidence, outlier_execution = self._game_outliers(baseline, comparison, windows[1], primary_metric, selected_manifests)
        aggregate.extend(outlier_evidence)
        executions.append(outlier_execution)

        if not scoped_download:
            benchmark_evidence, benchmark_execution = self._league_benchmarks(
                team, datasets, windows, request.scope.season_type, selected_metrics, selected_manifests, analysis_domain
            )
            aggregate.extend(benchmark_evidence)
            executions.append(benchmark_execution)

        situational_evidence, situational_execution = self._situational_splits(
            baseline, comparison, primary_metric, selected_splits, selected_manifests
        )
        aggregate.extend(situational_evidence)
        executions.append(situational_execution)

        mix_evidence, mix_execution = self._play_mix(baseline, comparison, selected_splits, selected_manifests)
        aggregate.extend(mix_evidence)
        executions.append(mix_execution)

        change_evidence, change_execution = self._change_points(comparison, windows[1], primary_metric, selected_manifests)
        aggregate.extend(change_evidence)
        executions.append(change_execution)

        player_manifest_map = {manifest.manifest_id: manifest for manifest in selected_manifests}
        for dataset in ("rosters", "weekly_rosters", "injuries", "snap_counts", "participation", "depth_charts", "players"):
            if dataset == "players":
                manifest = supplemental_manifests.get(dataset, {}).get(0)
                if manifest:
                    player_manifest_map[manifest.manifest_id] = manifest
                continue
            for window in windows:
                manifest = supplemental_manifests.get(dataset, {}).get(window.season)
                if manifest:
                    player_manifest_map[manifest.manifest_id] = manifest
        player_manifests = list(player_manifest_map.values())
        player_weeks = normalize_player_weeks(
            team,
            windows,
            datasets,
            supplemental.get("rosters", {}),
            supplemental.get("injuries", {}),
            supplemental.get("snap_counts", {}),
            request.scope.season_type,
            weekly_rosters=supplemental.get("weekly_rosters", {}),
            participation=supplemental.get("participation", {}),
            depth_charts=supplemental.get("depth_charts", {}),
            player_directory=supplemental.get("players", {}).get(0),
        )
        player_week_evidence, player_week_execution = self._player_week_coverage(team, windows, player_weeks, player_manifests)
        aggregate.extend(player_week_evidence)
        executions.append(player_week_execution)

        depth_result = self._depth_chart_context(player_weeks, windows, player_manifests)
        if depth_result:
            depth_evidence, depth_execution = depth_result
            aggregate.extend(depth_evidence)
            executions.append(depth_execution)

        if not defense:
            usage_evidence, usage_execution = self._player_usage_change(player_weeks, windows, player_manifests)
            aggregate.extend(usage_evidence)
            executions.append(usage_execution)

        availability_by_position = self._position_group_availability(player_weeks, windows, player_manifests)
        if availability_by_position:
            position_availability_evidence, position_availability_execution = availability_by_position
            aggregate.extend(position_availability_evidence)
            executions.append(position_availability_execution)

        continuity_result = self._lineup_continuity(player_weeks, windows, player_manifests)
        if continuity_result:
            continuity_evidence, continuity_executions = continuity_result
            aggregate.extend(continuity_evidence)
            executions.extend(continuity_executions)

        if not defense:
            pair_evidence, pair_execution = self._qb_receiver_pairs(baseline, comparison, selected_manifests)
            aggregate.extend(pair_evidence)
            executions.append(pair_execution)

        missing_supplemental: list[str] = []
        roster_result = self._roster_context(team, windows, supplemental.get("rosters", {}), supplemental_manifests.get("rosters", {}))
        if roster_result:
            roster_evidence, roster_execution = roster_result
            aggregate.extend(roster_evidence)
            executions.append(roster_execution)
        else:
            missing_supplemental.append("rosters")

        availability_result = self._availability_context(
            team, windows, supplemental.get("injuries", {}), supplemental_manifests.get("injuries", {})
        )
        if availability_result:
            availability_evidence, availability_executions = availability_result
            aggregate.extend(availability_evidence)
            executions.extend(availability_executions)
        else:
            missing_supplemental.append("injuries")

        if any(window.season not in supplemental_manifests.get("snap_counts", {}) for window in windows):
            missing_supplemental.append("snap_counts")
        for dataset_name in ("weekly_rosters", "depth_charts"):
            if any(window.season not in supplemental_manifests.get(dataset_name, {}) for window in windows):
                missing_supplemental.append(dataset_name)

        # Next Gen Stats describe the team's own passers, receivers and runners, so a defensive report skips them.
        nextgen_result = None if defense else self._nextgen_context(
            team,
            windows,
            supplemental.get("nextgen_passing", {}),
            supplemental_manifests.get("nextgen_passing", {}),
        )
        if nextgen_result:
            nextgen_evidence, nextgen_execution = nextgen_result
            aggregate.extend(nextgen_evidence)
            executions.append(nextgen_execution)
        elif not defense:
            missing_supplemental.append("nextgen_passing")

        for dataset_name, stat_type in () if defense else (("nextgen_receiving", "receiving"), ("nextgen_rushing", "rushing")):
            context = self._nextgen_context(
                team,
                windows,
                supplemental.get(dataset_name, {}),
                supplemental_manifests.get(dataset_name, {}),
                stat_type,
            )
            if context:
                context_evidence, context_execution = context
                aggregate.extend(context_evidence)
                executions.append(context_execution)
            else:
                missing_supplemental.append(dataset_name)

        participation_result = self._play_level_context(
            windows,
            [baseline, comparison],
            supplemental.get("participation", {}),
            supplemental_manifests.get("participation", {}),
            manifests,
            "join_participation_context",
            "participation",
            {
                "pressure_rate": "Pressure rate generated",
                "man_coverage_rate": "Man-coverage rate",
                "defenders_in_box": "Defenders in the box",
                "number_of_pass_rushers": "Number of pass rushers",
                "time_to_throw": "Opposing time to throw",
            }
            if defense
            else {
                "pressure_rate": "Pressure rate",
                "man_coverage_rate": "Man-coverage rate",
                "defenders_in_box": "Defenders in the box",
                "number_of_pass_rushers": "Number of pass rushers",
                "time_to_throw": "Time to throw",
                "n_offense": "Recorded offensive players",
                "n_defense": "Recorded defensive players",
            },
            side="defense" if defense else "offense",
        )
        if participation_result:
            participation_evidence, participation_execution = participation_result
            aggregate.extend(participation_evidence)
            executions.append(participation_execution)
        else:
            missing_supplemental.append("participation")

        ftn_result = self._play_level_context(
            windows,
            [baseline, comparison],
            supplemental.get("ftn_charting", {}),
            supplemental_manifests.get("ftn_charting", {}),
            manifests,
            "join_ftn_charting",
            "ftn",
            {
                "n_blitzers": "Number of blitzers",
                "n_pass_rushers": "Number of pass rushers",
                "n_defense_box": "Charted defenders in the box",
                "is_qb_out_of_pocket": "Opposing quarterback out-of-pocket rate",
                "is_interception_worthy": "Opposing interception-worthy throw rate",
                "is_play_action": "Play action faced rate",
                "is_screen_pass": "Screens faced rate",
                "is_motion": "Pre-snap motion faced rate",
            }
            if defense
            else {
                "is_motion": "Pre-snap motion rate",
                "is_play_action": "Play-action rate",
                "is_screen_pass": "Screen rate",
                "is_rpo": "RPO rate",
                "is_qb_out_of_pocket": "Quarterback out-of-pocket rate",
                "is_interception_worthy": "Interception-worthy throw rate",
                "is_catchable_ball": "Catchable-ball rate",
                "is_drop": "Drop rate",
                "n_blitzers": "Number of blitzers",
                "n_pass_rushers": "Number of pass rushers",
                "is_qb_fault_sack": "Quarterback-fault sack rate",
            },
            side="defense" if defense else "offense",
        )
        if ftn_result:
            ftn_evidence, ftn_execution = ftn_result
            aggregate.extend(ftn_evidence)
            executions.append(ftn_execution)
        else:
            missing_supplemental.append("ftn_charting")

        pfr_metric_sets = {
            "pfr_passing": {
                "passing_drop_pct": "Passing drop rate",
                "passing_bad_throw_pct": "Bad-throw rate",
                "times_blitzed": "Times blitzed",
                "times_hurried": "Times hurried",
                "times_hit": "Quarterback hits",
                "times_pressured_pct": "Pressure rate",
            },
            "pfr_rushing": {
                "rushing_yards_before_contact": "Yards before contact",
                "rushing_yards_after_contact": "Yards after contact",
                "rushing_broken_tackles": "Broken tackles",
            },
            "pfr_receiving": {
                "receiving_drop": "Receiver drops",
                "receiving_drop_pct": "Receiver drop rate",
                "receiving_broken_tackles": "Receiving broken tackles",
            },
            "pfr_defense": {
                "def_times_blitzed": "Defensive blitzes",
                "def_times_hurried": "Defensive hurries",
                "def_times_hitqb": "Defensive quarterback hits",
                "def_targets": "Coverage targets",
                # PFR rows are one defender per game, so these read as an average per defender-game.
                **({"def_pressures": "Pressures per defender-game",
                    "def_missed_tackles": "Missed tackles per defender-game"} if defense else {}),
            },
        }
        if defense:
            pfr_metric_sets = {"pfr_defense": pfr_metric_sets["pfr_defense"]}
        for dataset_name, candidates in pfr_metric_sets.items():
            pfr_result = self._published_stat_context(
                team,
                windows,
                supplemental.get(dataset_name, {}),
                supplemental_manifests.get(dataset_name, {}),
                "join_pfr_advanced_stats",
                dataset_name,
                candidates,
            )
            if pfr_result:
                pfr_evidence, pfr_execution = pfr_result
                aggregate.extend(pfr_evidence)
                executions.append(pfr_execution)
            else:
                missing_supplemental.append(dataset_name)

        schedule_result = self._schedule_context(team, windows, supplemental.get("schedules", {}),
                                                 supplemental_manifests.get("schedules", {}))
        if schedule_result:
            schedule_evidence, schedule_execution = schedule_result
            aggregate.extend(schedule_evidence)
            executions.append(schedule_execution)
        else:
            missing_supplemental.append("schedules")

        play_parameters = {
            "team": team,
            "windows": [window.model_dump() for window in windows],
            "per_window": 4,
            "selector_version": "diverse-v1",
            "selection_metric": primary_metric,
            "minimum_absolute_epa": 0.0,
        }
        play_id = stable_id("execution", {"tool": "find_representative_plays", **play_parameters})
        play_started_at, play_started = datetime.now(UTC), perf_counter()
        plays = self._representative_plays(
            comparison,
            team,
            manifests[endpoint_seasons[1]],
            play_id,
            minimum_absolute_epa=float(play_parameters["minimum_absolute_epa"]),
            baseline_frame=baseline,
            baseline_manifest=manifests[endpoint_seasons[0]],
            primary_source=METRICS[primary_metric][0],
            metric_label=METRICS[primary_metric][1],
            per_window=int(play_parameters["per_window"]),
        )
        enriched_plays = {}
        for window in windows:
            window_plays = [play for play in plays if play.season == window.season]
            for play in self._enrich_representative_plays(
                    window_plays,
                    supplemental.get("participation", {}).get(window.season),
                    supplemental.get("ftn_charting", {}).get(window.season),
                    {
                        "players": supplemental.get("players", {}).get(0),
                        "weekly_rosters": supplemental.get("weekly_rosters", {}).get(window.season),
                        "rosters": supplemental.get("rosters", {}).get(window.season),
                    },
                    {
                        dataset: supplemental.get(dataset, {}).get(window.season)
                        for dataset in ("depth_charts", "schedules", "snap_counts")
                    },
            ):
                enriched_plays[play.evidence_id] = play
        plays = [enriched_plays.get(play.evidence_id, play) for play in plays]
        executions.append(
            _execution_record(
                "find_representative_plays",
                play_id,
                play_parameters,
                plays,
                selected_manifests,
                play_started_at,
                play_started,
            )
        )
        charts = self._charts(aggregate, baseline, comparison, windows, season_frames, primary_metric, analysis_domain)
        accounting_gap = None
        if (analysis_domain, primary_metric) in {("offense", "epa_per_play"), ("defense", "epa_per_play_allowed")}:
            accounting, execution, chart, accounting_gap = phase_accounting(baseline, comparison, selected_manifests, analysis_domain)
            aggregate.extend(accounting)
            if execution:
                executions.append(execution)
                charts.append(chart)
                from sports_analyst.analysis.calculations import needs_phase_accounting

                if needs_phase_accounting(request.question):
                    phase_examples = []
                    phase_id = stable_id("execution", {"accounting": execution.execution_id, "tool": "find_phase_examples"})
                    for item in accounting:
                        category = item.context["category"]
                        examples = self._representative_plays(
                            classified(comparison).filter(pl.col("phase") == category), team,
                            manifests[windows[1].season], phase_id, per_window=1,
                            baseline_frame=classified(baseline).filter(pl.col("phase") == category),
                            baseline_manifest=manifests[windows[0].season])
                        phase_examples.extend(play.model_copy(update={"selection_reason":
                            f"Recorded example of {item.label}; illustrates the category, not its aggregate contribution. "
                            + (play.selection_reason or "")}) for play in examples)
                    existing_ids = {play.evidence_id for play in plays}
                    phase_examples = [play for play in phase_examples if play.evidence_id not in existing_ids]
                    plays.extend(phase_examples)
                    executions.append(_execution_record("find_phase_examples", phase_id,
                        {"accounting_execution_id": execution.execution_id}, phase_examples, selected_manifests,
                        datetime.now(UTC), perf_counter()))
        caveats = [
            "The analysis is observational; football interpretations are not causal estimates.",
            "EPA, CPOE, and other nflverse model outputs inherit their model assumptions.",
            "Formation and personnel conclusions are omitted when source fields or subgroup samples are insufficient.",
            *player_weeks.caveats,
        ]
        if scoped_download:
            caveats.append("League ranks, percentiles and opponent adjustments require full-league data and are omitted for team-scoped data.")
        if missing_supplemental:
            caveats.append(
                "Supplemental tools were skipped because these datasets were not selected for this run or were not synced for both windows: "
                + ", ".join(missing_supplemental) + "."
            )
        if accounting_gap:
            caveats.append(accounting_gap)
        if season_frames:
            caveats.append(
                "Season-range trends include every selected season; situational decompositions, representative plays, and contextual "
                "diagnostics compare the range's first and final seasons."
            )
        return NFLAnalysisResult(aggregate, plays, charts, executions, caveats)
