from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA_VERSION = "1.0"
ANALYTICS_VERSION = "1.0"
NFLVERSE_LICENSE = "CC-BY-4.0"
NFLVERSE_ATTRIBUTION = "Data provided by nflverse and its contributors."
# Each season is measured separately for both subjects, so the range bounds the work.
MAX_HEAD_TO_HEAD_SEASONS = 6


class ClaimType(StrEnum):
    MEASURED = "measured"
    INTERPRETATION = "interpretation"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class DatasetManifest(BaseModel):
    model_config = ConfigDict(frozen=True)
    manifest_id: str
    sport: str = "nfl"
    competition: str | None = None
    partition_key: str | None = Field(default=None, pattern=r"^(?:(?:team|player|game):[0-9]+|team:[A-Z]{2,4})$")
    download_scope: Literal["league", "team"] | None = None
    source_scope: Literal["league", "team"] | None = None
    source_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    # Legacy manifests remain the primary, version-1 channel. Upstream adapters
    # use explicit channels so they never replace a sport's analysis snapshot.
    provider_id: str = Field(default="primary", pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    processing_version: str = Field(default="1", pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    resolution_version: str | None = None
    input_manifest_ids: list[str] = Field(default_factory=list)
    source_inputs: list[dict[str, Any]] = Field(default_factory=list)
    dataset: str = "play_by_play"
    season: int = Field(ge=0, le=2100, description="NFL season, or 0 for a shared reference table")
    source_url: str
    acquired_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    sha256: str
    row_count: int = Field(ge=0)
    columns: list[str]
    schema_version: str = SCHEMA_VERSION
    package_version: str
    license: str = NFLVERSE_LICENSE
    attribution: str = NFLVERSE_ATTRIBUTION
    local_path: str
    file_size: int | None = Field(default=None, ge=0)
    modified_ns: int | None = Field(default=None, ge=0)
    coverage: dict[str, int] = Field(default_factory=dict)
    availability: Literal["available", "partial", "source_unavailable", "download_failed", "season_unverified"] = "available"
    availability_message: str | None = None


class AnalysisWindow(BaseModel):
    model_config = ConfigDict(frozen=True)
    season: int = Field(ge=1999, le=2100)
    weeks: tuple[int, int] = (1, 22)
    segment: str | None = None
    start_date: str | None = None
    end_date: str | None = None

    @field_validator("start_date", "end_date")
    @classmethod
    def validate_date(cls, value: str | None) -> str | None:
        if value is not None:
            date.fromisoformat(value)
        return value

    @field_validator("weeks", mode="before")
    @classmethod
    def normalize_weeks(cls, value: object) -> object:
        if value is None:
            return (1, 22)
        return value

    @model_validator(mode="after")
    def validate_weeks(self) -> AnalysisWindow:
        start, end = self.weeks
        if not 1 <= start <= end <= 22:
            raise ValueError("weeks must be an inclusive range between 1 and 22")
        return self

    @field_validator("segment", mode="before")
    @classmethod
    def normalize_segment(cls, value: object) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip().lower().replace("-", "_").replace(" ", "_")
        return normalized or None

    @property
    def period_type(self) -> str:
        if self.start_date or self.end_date:
            return "date_range"
        return "season_segment" if self.segment else "week_range"


class AnalysisSubject(BaseModel):
    model_config = ConfigDict(frozen=True)
    type: Literal["team", "player"] = "team"
    id: str = Field(min_length=1, max_length=128)
    team_id: str | None = Field(default=None, max_length=128)
    display_name: str | None = Field(default=None, max_length=256)

    @field_validator("id", "team_id", "display_name", mode="before")
    @classmethod
    def normalize_identifier(cls, value: object) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None


class AnalysisScope(BaseModel):
    model_config = ConfigDict(frozen=True)
    team: str = Field(min_length=1, max_length=64)
    competition: str | None = None
    baseline: AnalysisWindow
    comparison: AnalysisWindow
    season_type: Literal["REG", "POST", "ALL"] = "REG"
    comparison_design: Literal["full_seasons", "week_ranges", "before_after", "season_segments", "before_after_milestone", "date_ranges",
                               "head_to_head"] = "week_ranges"

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_seasons(cls, value: object) -> object:
        if not isinstance(value, dict) or "baseline" in value or "comparison" in value:
            return value
        migrated = dict(value)
        baseline_season = migrated.pop("baseline_season", None)
        comparison_season = migrated.pop("comparison_season", None)
        if baseline_season is not None:
            migrated["baseline"] = {"season": baseline_season, "weeks": [1, 22]}
        if comparison_season is not None:
            migrated["comparison"] = {"season": comparison_season, "weeks": [1, 22]}
        return migrated

    @field_validator("team", mode="before")
    @classmethod
    def normalize_team(cls, value: object) -> str:
        return str(value).strip().upper()

    @property
    def baseline_season(self) -> int:
        return self.baseline.season

    @property
    def comparison_season(self) -> int:
        return self.comparison.season

    @property
    def season_range(self) -> bool:
        """Every season from baseline through comparison is analysed, not only the two endpoints."""
        return self.comparison_design == "full_seasons" or (
            self.comparison_design == "head_to_head" and self.baseline.season < self.comparison.season)

    @property
    def included_seasons(self) -> list[int]:
        if self.season_range:
            return list(range(self.baseline.season, self.comparison.season + 1))
        return list(dict.fromkeys((self.baseline.season, self.comparison.season)))

    @model_validator(mode="after")
    def validate_windows(self) -> AnalysisScope:
        if self.comparison_design == "head_to_head":
            # Two subjects share one period: a single window, or a range of complete seasons.
            if self.baseline == self.comparison:
                return self
            if any(window.weeks != (1, 22) or window.segment or window.start_date or window.end_date
                   for window in (self.baseline, self.comparison)):
                raise ValueError("head-to-head season ranges must use complete seasons")
            if self.baseline.season > self.comparison.season:
                raise ValueError("head-to-head season range end must not be earlier than its start")
            if self.comparison.season - self.baseline.season + 1 > MAX_HEAD_TO_HEAD_SEASONS:
                raise ValueError(f"head-to-head season ranges cover at most {MAX_HEAD_TO_HEAD_SEASONS} seasons")
            return self
        if self.baseline == self.comparison:
            raise ValueError("comparison windows must differ")
        if self.comparison_design == "date_ranges" and any(
            not window.start_date or not window.end_date for window in (self.baseline, self.comparison)
        ):
            raise ValueError("date-range comparisons require a start and end date for both windows")
        for window in (self.baseline, self.comparison):
            if window.start_date and window.end_date and window.start_date > window.end_date:
                raise ValueError("window start_date must be on or before end_date")
        if self.comparison_design == "full_seasons":
            if (
                self.baseline.segment is None
                and self.comparison.segment is None
                and (self.baseline.weeks != (1, 22) or self.comparison.weeks != (1, 22))
            ):
                raise ValueError("full-season ranges must use complete seasons")
            if self.baseline.season >= self.comparison.season:
                raise ValueError("full-season range end must be later than its start")
        if self.comparison_design in {"before_after", "before_after_milestone"} and self.baseline.season != self.comparison.season:
            raise ValueError("before-and-after windows must use the same season")
        if self.comparison_design in {"season_segments", "before_after_milestone"} and (
            not self.baseline.segment or not self.comparison.segment
        ):
            raise ValueError("NBA segment comparisons require a segment for both windows")
        return self


class AnalysisRequest(BaseModel):
    sport: str = "nfl"
    subject: AnalysisSubject | None = None
    comparison_subject: AnalysisSubject | None = None
    question: str = Field(min_length=3, max_length=2_000)
    scope: AnalysisScope
    analysis_domain: str = "passing"
    metrics: list[str] = Field(default_factory=list)
    splits: list[str] = Field(default_factory=list)
    parent_investigation_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def migrate_sport_and_subject(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        sport = str(migrated.get("sport") or "nfl").strip().lower()
        migrated["sport"] = sport
        scope = dict(migrated.get("scope") or {})
        subject = migrated.get("subject")
        if subject is None:
            team = str(scope.get("team") or "").strip()
            if team:
                migrated["subject"] = {"type": "team", "id": team}
        elif isinstance(subject, dict) and not scope.get("team"):
            scope["team"] = subject.get("team_id") or (subject.get("id") if subject.get("type", "team") == "team" else "NBA")
            migrated["scope"] = scope
        return migrated

    @field_validator("sport", "analysis_domain", mode="before")
    @classmethod
    def normalize_string(cls, value: object) -> str:
        return str(value).strip().lower()

    @field_validator("metrics", "splits")
    @classmethod
    def normalize_metrics(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(item.strip().lower() for item in value if item.strip()))

    @model_validator(mode="after")
    def validate_comparison_subject(self) -> AnalysisRequest:
        if self.comparison_subject is None:
            return self
        if self.scope.comparison_design != "head_to_head":
            raise ValueError("a second subject requires a head-to-head comparison")
        if self.subject is None or self.subject.type != self.comparison_subject.type:
            raise ValueError("head-to-head comparisons need two teams or two players")
        if self.subject.id == self.comparison_subject.id:
            raise ValueError("choose two different subjects to compare")
        return self


class TeamOption(BaseModel):
    value: str
    label: str
    group: str | None = None  # e.g. a college team's conference, for grouped pickers


class MetricOption(BaseModel):
    value: str
    label: str
    category: str
    description: str
    analysis_domain: str = "passing"
    available_seasons: list[int] = Field(default_factory=list)
    preparable_seasons: list[int] = Field(default_factory=list)
    subject_types: list[str] = Field(default_factory=lambda: ["team"])


class MetricDefinition(BaseModel):
    value: str
    label: str
    category: str
    description: str
    formula: str
    qualifying_plays: str
    interpretation: str
    higher_is_better: bool | None = None
    limitations: list[str] = Field(default_factory=list)


class PlayerOption(BaseModel):
    player_id: str
    name: str
    teams: list[str] = Field(default_factory=list)
    positions: list[str] = Field(default_factory=list)
    seasons: list[int] = Field(default_factory=list)
    seasons_by_domain: dict[str, list[int]] = Field(default_factory=dict)
    discovery_source: str | None = None


class SplitDimensionOption(BaseModel):
    value: str
    label: str
    description: str
    available_seasons: list[int] = Field(default_factory=list)


class ComparisonWindowOption(BaseModel):
    value: str
    label: str
    description: str


class DataSetup(BaseModel):
    required_datasets: list[str] = Field(default_factory=list)
    recommended_datasets: list[str] = Field(default_factory=list)
    descriptions: dict[str, str] = Field(default_factory=dict)
    label: str = "Recommended data"
    description: str = "Choose sources for your analysis."
    # The shared download standard (datasets/tiers.py): league-tier packages always cover the whole league; detail
    # packages download per team, per season file, or on demand.
    league_datasets: list[str] = Field(default_factory=list)
    detail_datasets: list[str] = Field(default_factory=list)
    detail_strategy: Literal["season_file", "on_demand", "per_team"] = "season_file"


class AnalysisOptions(BaseModel):
    automatic_preparation: bool = False
    preparable_seasons: list[int] = Field(default_factory=list)
    data_setup: DataSetup = Field(default_factory=DataSetup)
    sport: str
    teams: list[TeamOption]
    available_seasons: list[int]
    syncable_seasons: list[int]
    metrics: list[MetricOption]
    default_metrics: list[str]
    analysis_domains: list[dict[str, str]] = Field(default_factory=list)
    default_metrics_by_domain: dict[str, list[str]] = Field(default_factory=dict)
    split_dimensions: list[SplitDimensionOption]
    comparison_windows: list[ComparisonWindowOption]
    week_values: list[int] = Field(default_factory=lambda: list(range(1, 23)))
    syncable_datasets: list[str] = Field(default_factory=list)
    dataset_min_seasons: dict[str, int | None] = Field(default_factory=dict)
    dataset_available_seasons: dict[str, list[int]] = Field(default_factory=dict)
    subject_types: list[dict[str, str]] = Field(default_factory=lambda: [{"value": "team", "label": "Team"}])
    season_segments: list[dict[str, str]] = Field(default_factory=list)
    segment_availability: dict[str, list[str]] = Field(default_factory=dict)
    optional_capabilities: dict[str, bool] = Field(default_factory=dict)
    # The season still being played; the form defaults to the latest completed ones.
    current_season: int | None = None


class SportOption(BaseModel):
    value: str
    label: str
    available: bool = True
    live_available: bool = False
    live_message: str | None = None


class PlannedToolCall(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    purpose: str


class AnalysisPlan(BaseModel):
    plan_id: str
    question: str
    scope: AnalysisScope
    calls: list[PlannedToolCall]
    limitations: list[str] = Field(default_factory=list)


class ToolDefinition(BaseModel):
    name: str
    description: str
    version: str = ANALYTICS_VERSION
    input_schema: dict[str, Any] = Field(default_factory=dict)


class ToolExecutionRecord(BaseModel):
    execution_id: str
    tool: str
    version: str = ANALYTICS_VERSION
    parameters: dict[str, Any]
    started_at: datetime
    duration_ms: int = Field(ge=0)
    result_sha256: str
    dataset_manifest_ids: list[str]
    sql: str | None = None


class AggregateEvidence(BaseModel):
    model_config = ConfigDict(frozen=True)
    evidence_id: str
    metric: str
    label: str
    value: float | int | str | None
    baseline_value: float | int | None = None
    comparison_value: float | int | None = None
    unit: str | None = None
    sample_size: int = Field(ge=0)
    confidence_low: float | None = None
    confidence_high: float | None = None
    row_set_sha256: str
    dataset_manifest_ids: list[str]
    tool_execution_id: str
    caveats: list[str] = Field(default_factory=list)
    context: dict[str, Any] = Field(default_factory=dict)


class SpecialTeamsContext(BaseModel):
    kind: Literal["field_goal", "extra_point", "punt", "kickoff"]
    kicking_team: str | None = None
    receiving_team: str | None = None
    kicker: str | None = None
    returner: str | None = None
    start_yards_to_goal: float | None = None
    landing_yards_to_goal: float | None = None
    end_yards_to_goal: float | None = None
    kick_distance: float | None = None
    return_yards: float | None = None
    result: str | None = None
    blocked: bool | None = None
    touchback: bool | None = None
    fair_catch: bool | None = None
    out_of_bounds: bool | None = None
    downed: bool | None = None
    onside: bool | None = None
    own_recovery: bool | None = None
    return_touchdown: bool | None = None
    no_play: bool | None = None
    source: str | None = None


class LineupCandidate(BaseModel):
    """A player who may fill an unrecorded lineup slot; never confirmed on the field for the play."""

    model_config = ConfigDict(frozen=True)
    name: str
    position: str
    # projected: listed as a starter on the team's depth chart before kickoff.
    # played: logged snaps on this side of the ball in this game.
    status: Literal["projected", "played"]
    snap_share: float | None = None


class DefensivePlaymakers(BaseModel):
    """Defenders the play-by-play credits with one kind of play, such as a sack or a pass breakup."""

    model_config = ConfigDict(frozen=True)
    role: str
    players: list[str]


class PlayVisualization(BaseModel):
    model_config = ConfigDict(frozen=True)
    sport: str = "nfl"
    source_packages: list[str] = Field(default_factory=list)
    week: int | None = None
    quarter: int | None = None
    clock: str | None = None
    down: int | None = None
    yards_to_go: float | None = None
    yardline_100: float | None = None
    possession_team: str | None = None
    defensive_team: str | None = None
    possession_score: int | None = None
    defensive_score: int | None = None
    possession_timeouts: int | None = None
    defensive_timeouts: int | None = None
    score_differential: float | None = None
    goal_to_go: bool | None = None
    play_type: str | None = None
    special_teams: SpecialTeamsContext | None = None
    formation: str | None = None
    personnel: str | None = None
    defensive_personnel: str | None = None
    shotgun: bool | None = None
    no_huddle: bool | None = None
    pass_length: str | None = None
    pass_location: str | None = None
    run_location: str | None = None
    run_gap: str | None = None
    air_yards: float | None = None
    yards_after_catch: float | None = None
    yards_gained: float | None = None
    complete_pass: bool | None = None
    interception: bool | None = None
    fumble: bool | None = None
    fumble_lost: bool | None = None
    return_yards: float | None = None
    return_team: str | None = None
    turnover_player: str | None = None
    defensive_playmakers: list[DefensivePlaymakers] = Field(default_factory=list)
    recovery_player: str | None = None
    recovery_team: str | None = None
    recovery_yards: float | None = None
    passer: str | None = None
    receiver: str | None = None
    rusher: str | None = None
    touchdown: bool | None = None
    turnover: bool | None = None
    sack: bool | None = None
    penalty: bool | None = None
    first_down: bool | None = None
    win_probability: float | None = None
    win_probability_added: float | None = None
    defenders_in_box: int | None = None
    pass_rushers: int | None = None
    route: str | None = None
    coverage_type: str | None = None
    man_zone: str | None = None
    pressure: bool | None = None
    time_to_throw: float | None = None
    motion: bool | None = None
    play_action: bool | None = None
    rpo: bool | None = None
    screen: bool | None = None
    catchable_ball: bool | None = None
    receiver_drop: bool | None = None
    starting_hash: str | None = None
    qb_location: str | None = None
    offense_backfield_count: int | None = None
    defense_box_count: int | None = None
    blitzers: int | None = None
    trick_play: bool | None = None
    qb_out_of_pocket: bool | None = None
    interception_worthy: bool | None = None
    throw_away: bool | None = None
    read_thrown: str | None = None
    contested_ball: bool | None = None
    created_reception: bool | None = None
    qb_sneak: bool | None = None
    qb_fault_sack: bool | None = None
    offense_names: list[str] = Field(default_factory=list)
    offense_positions: list[str] = Field(default_factory=list)
    defense_names: list[str] = Field(default_factory=list)
    defense_positions: list[str] = Field(default_factory=list)
    # Player IDs the play-by-play credits on this play (passer, ball carrier, target; defenders credited with a
    # stat). They were on the field, so they name lineup slots when participation data is not published yet.
    offense_credited_ids: list[str] = Field(default_factory=list)
    defense_credited_ids: list[str] = Field(default_factory=list)
    # When participation is missing: depth-chart starters, then players with snaps in this game, most used first.
    offense_lineup_candidates: list[LineupCandidate] = Field(default_factory=list)
    defense_lineup_candidates: list[LineupCandidate] = Field(default_factory=list)
    lineup_basis: str | None = None
    # Shared venue fields and basketball-specific evidence remain optional so
    # legacy investigation bundles continue to validate without a migration.
    period: int | None = None
    event_type: str | None = None
    action_type: str | None = None
    player_id: str | None = None
    player_name: str | None = None
    team_id: str | None = None
    team_abbreviation: str | None = None
    home_team_abbreviation: str | None = None
    away_team_abbreviation: str | None = None
    home_score: int | None = None
    away_score: int | None = None
    scoring_play: bool | None = None
    shooting_play: bool | None = None
    shot_result: str | None = None
    shot_value: int | None = None
    shot_distance: float | None = None
    shot_x: float | None = None
    shot_y: float | None = None
    shot_coordinate_system: str | None = None
    possession_number: int | None = None
    offense_player_ids: list[str] = Field(default_factory=list)
    defense_player_ids: list[str] = Field(default_factory=list)
    game_date: str | None = None
    home_team_name: str | None = None
    away_team_name: str | None = None
    quarter_seconds_remaining: float | None = None
    game_seconds_remaining: float | None = None
    soccer_timeline: list[dict[str, Any]] = Field(default_factory=list)
    soccer_analytics: list[dict[str, Any]] = Field(default_factory=list)
    soccer_analytics_manifest_ids: list[str] = Field(default_factory=list)
    soccer_actions: list[dict[str, Any]] = Field(default_factory=list)
    soccer_actions_count: int = 0
    cfb_statistics: dict[str, Any] = Field(default_factory=dict)
    cfb_scoring_events: list[dict[str, Any]] = Field(default_factory=list)
    competition_stage: str | None = None
    match_status_detail: str | None = None
    match_notes: str | None = None
    home_shootout_score: float | None = None
    away_shootout_score: float | None = None
    home_expected_goals: float | None = None
    away_expected_goals: float | None = None
    secondary_player_name: str | None = None
    secondary_player_role: str | None = None
    tertiary_player_name: str | None = None
    tertiary_player_role: str | None = None
    # College basketball game state after the event: team fouls this half, the free-throw state each team shoots in
    # ("one_and_one", "double_bonus"), and the event player's fouls so far.
    home_team_fouls: int | None = None
    away_team_fouls: int | None = None
    home_bonus: str | None = None
    away_bonus: str | None = None
    player_fouls: int | None = None
    player_fouled_out: bool | None = None
    # College teams are keyed by ESPN team id; these are the recorded short codes to show beside the ids.
    home_team_code: str | None = None
    away_team_code: str | None = None


class PlayEvidence(BaseModel):
    model_config = ConfigDict(frozen=True)
    sport: str = "nfl"
    evidence_id: str
    season: int
    game_id: str
    play_id: int
    team: str
    description: str
    epa: float | None = None
    metric_value: float | None = None
    supporting: bool = True
    window: Literal["baseline", "comparison"] | None = None
    evidence_role: Literal["typical", "metric_example", "supports_change", "counterexample"] | None = None
    selection_reason: str | None = None
    selection_metric: str | None = None
    candidate_pool_size: int | None = None
    selector_version: str | None = None
    dataset_manifest_id: str
    tool_execution_id: str | None = None
    visualization: PlayVisualization | None = None


class Claim(BaseModel):
    model_config = ConfigDict(frozen=True)
    claim_id: str
    claim_type: ClaimType
    statement: str = Field(min_length=1, max_length=1_500)
    evidence_ids: list[str] = Field(min_length=1)
    confidence: Literal["low", "medium", "high"] = "medium"

    @field_validator("evidence_ids")
    @classmethod
    def unique_evidence(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))


class ChartArtifact(BaseModel):
    chart_id: str
    title: str
    specification: dict[str, Any]
    evidence_ids: list[str]


class InvestigationRun(BaseModel):
    sport: str = "nfl"
    subject: AnalysisSubject | None = None
    comparison_subject: AnalysisSubject | None = None
    investigation_id: str
    parent_investigation_id: str | None = None
    question: str
    scope: AnalysisScope
    analysis_domain: str = "passing"
    metrics: list[str] = Field(default_factory=list)
    splits: list[str] = Field(default_factory=list)
    status: RunStatus = RunStatus.QUEUED
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    error: str | None = None


class InvestigationBundle(BaseModel):
    schema_version: str = SCHEMA_VERSION
    run: InvestigationRun
    plan: AnalysisPlan
    summary: str
    claims: list[Claim]
    aggregate_evidence: list[AggregateEvidence]
    play_evidence: list[PlayEvidence]
    charts: list[ChartArtifact]
    executions: list[ToolExecutionRecord]
    dataset_manifests: list[DatasetManifest]
    methodological_caveats: list[str]
    model_id: str | None = None
    fallback_used: bool = False
    # The prompt text in effect when this report was made; None for reports saved before it was recorded.
    prompt_fingerprint: str | None = None

    @model_validator(mode="after")
    def validate_citations(self) -> InvestigationBundle:
        known = {item.evidence_id for item in self.aggregate_evidence} | {item.evidence_id for item in self.play_evidence}
        for claim in self.claims:
            missing = set(claim.evidence_ids) - known
            if missing:
                raise ValueError(f"claim {claim.claim_id} cites unknown evidence: {sorted(missing)}")
        return self


class InvestigationSummary(BaseModel):
    run: InvestigationRun
    summary: str
    model_id: str | None = None
    fallback_used: bool = False


class ProviderConfiguration(BaseModel):
    provider: str
    model: str
    endpoint: str | None = None
    reasoning_effort: str | None = None


class RuntimeCapabilities(BaseModel):
    job_progress_transport: Literal["stream", "poll"] = "stream"
    providers: list[str]
    configured_provider: str
    model_configured: bool
    custom_analysis: bool = False
    sports: list[str] = Field(default_factory=lambda: ["nfl"])
    export_formats: list[str] = Field(default_factory=lambda: ["html", "markdown"])


class CustomAnalysisRequest(BaseModel):
    code: str
    input_manifest_ids: list[str]


class CustomAnalysisResult(BaseModel):
    supported: bool = False
    message: str


@runtime_checkable
class CustomAnalysisRunner(Protocol):
    def execute(self, request: CustomAnalysisRequest) -> CustomAnalysisResult: ...


class DisabledCustomAnalysisRunner:
    def execute(self, request: CustomAnalysisRequest) -> CustomAnalysisResult:
        del request
        return CustomAnalysisResult(message="Custom code execution is not available in v1; add a tested plugin tool instead.")


def stable_id(prefix: str, payload: Any, length: int = 16) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()
    return f"{prefix}-{hashlib.sha256(encoded).hexdigest()[:length]}"
