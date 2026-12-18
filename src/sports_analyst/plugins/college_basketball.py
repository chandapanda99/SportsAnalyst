"""College basketball analysis on the shared basketball engine (NBA plugin), with college rules and identity.

Teams are identified by their ESPN team id: college abbreviations repeat across schools (two "PSC"s in 2025-26),
so before the engine runs, every team code column is rewritten to the team id and the recorded code is kept under
``*_code``. Division I membership and conferences come from the SportsDataverse conference file; standings name
the conferences. Men's basketball is offered today; women's uses the same code with ``WOMENS`` and ``WBB_RULES``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from datetime import timedelta
from typing import Any

import polars as pl

from sports_analyst.datasets.college_basketball import MENS, CollegeLeague, available_seasons, dataset_definitions
from sports_analyst.models import (
    AnalysisOptions,
    AnalysisRequest,
    ComparisonWindowOption,
    DatasetManifest,
    MetricDefinition,
    MetricOption,
    SplitDimensionOption,
    TeamOption,
    ToolDefinition,
)
from sports_analyst.plugins.basketball import MBB_RULES, WBB_RULES, BasketballLeague, BasketballRules, using_league
from sports_analyst.plugins.nba import (
    DEFAULTS as NBA_DEFAULTS,
)
from sports_analyst.plugins.nba import (
    DOMAINS as NBA_DOMAINS,
)
from sports_analyst.plugins.nba import (
    METRICS,
    PER_36,
    PUBLISHED_STATS,
    SPLIT_DIMENSIONS,
    NBAAnalysisResult,
    NBAPlugin,
)
from sports_analyst.plugins.nba_context import identifier
from sports_analyst.plugins.nba_segments import DATE_SEGMENT_PREFIX, date_bounds

# Box-score metrics the college files support. Plus/minus, lineups and usage built on NBA Stats packages wait for
# the NCAA lineup data (phase 4); per-36 rates become per-40.
UNSUPPORTED = {"plus_minus_per_game", "lineup_net_rating", "lineup_off_rating", "lineup_def_rating", "on_court_defensive_rating",
               "published_minutes_per_game", *PER_36}
COLLEGE_METRICS = [name for name in METRICS if name not in UNSUPPORTED]
DOMAINS = [
    {**domain, "description": "Team: opponent scoring and defensive efficiency. Player: steals, blocks, defensive boards and "
                              "fouls per 40 minutes."} if domain["value"] == "defense" else dict(domain)
    for domain in NBA_DOMAINS if domain["value"] not in {"impact", "lineups"}
]
DEFAULTS = {
    domain: [name.replace("_per_36", "_per_40") for name in metrics if name.replace("_per_36", "_per_40") in COLLEGE_METRICS]
    for domain, metrics in NBA_DEFAULTS.items() if domain not in {"impact", "lineups"}
}
DEFAULTS["defense"] = [name for name in DEFAULTS["defense"] if name != "on_court_defensive_rating"]
CLUTCH_DESCRIPTION = MBB_RULES.clutch_description()
COLLEGE_SPLITS = {
    **{name: value for name, value in SPLIT_DIMENSIONS.items() if name not in {"period", "clutch", "home_away", "rest"}},
    "home_away": ("Home / away / neutral", "Compare home, road and neutral-site games."),
    "rest": ("Rest", "Compare games on consecutive days, one day of rest, and two or more days of rest."),
    "period": ("Half", "Compare field-goal efficiency by half or overtime."),
    "clutch": ("Clutch time", f"{CLUTCH_DESCRIPTION}."),
}

NCAA_TOURNAMENT = r"(?i)NCAA (?:Men's|Women's|Division I)? ?Basketball Championship|NCAA Tournament|March Madness"
NIT = r"(?i)^NIT\b|National Invitation"
COLLEGE_SEGMENTS = [
    {"value": "full_season", "label": "Full season", "description": "All regular-season and postseason games."},
    {"value": "regular_season", "label": "Regular season",
     "description": "Games before the conference tournaments (non-conference and conference play)."},
    {"value": "nonconference", "label": "Non-conference", "description": "Regular-season games against teams outside the conference."},
    {"value": "conference", "label": "Conference play", "description": "Regular-season conference games."},
    {"value": "opening_month", "label": "Opening month", "description": "First 30 days of the season."},
    {"value": "playoffs", "label": "Postseason", "description": "Conference tournaments and national postseason games."},
    {"value": "conference_tournament", "label": "Conference tournament", "description": "Conference tournament games."},
    {"value": "ncaa_tournament", "label": "NCAA tournament", "description": "NCAA tournament games, including the opening round."},
    {"value": "nit", "label": "NIT", "description": "National Invitation Tournament games."},
]


def _flag(frame: pl.DataFrame, column: str) -> pl.Expr:
    return pl.col(column).cast(pl.Boolean, strict=False).fill_null(False) if column in frame.columns else pl.lit(False)


def college_segment_ids(frame: pl.DataFrame, season: int, segment: str) -> set[str]:
    """Game ids for a college segment from a prepared schedule (see nba_segments._prepared_schedule).

    ESPN records conference tournaments as regular-season games with a tournament id; they are counted as
    postseason here, so regular season and postseason never overlap.
    """
    del season
    if frame.is_empty():
        return set()
    if "status_type_completed" in frame.columns:
        # Schedules list the season's future games (and placeholder tournament games); only played games count.
        frame = frame.filter(_flag(frame, "status_type_completed"))
    segment = segment.lower()
    phase = pl.col("season_type").cast(pl.Int64, strict=False)
    conference = _flag(frame, "conference_competition")
    tournament = pl.col("tournament_id").is_not_null() if "tournament_id" in frame.columns else pl.lit(False)
    headline = pl.col("notes_headline").fill_null("").cast(pl.String)
    conference_tournament = (phase == 2) & conference & tournament
    regular = (phase == 2) & ~conference_tournament
    postseason = (phase == 3) | conference_tournament
    if segment.startswith(DATE_SEGMENT_PREFIX):
        start, end, window_phase = date_bounds(segment)
        selected = frame.filter({"regular_season": regular, "playoffs": postseason}.get(window_phase, phase.is_in([2, 3])))
        if start:
            selected = selected.filter(pl.col("game_date") >= start)
        if end:
            selected = selected.filter(pl.col("game_date") <= end)
    elif segment == "full_season":
        selected = frame.filter(phase.is_in([2, 3]))
    elif segment == "regular_season":
        selected = frame.filter(regular)
    elif segment == "nonconference":
        selected = frame.filter(regular & ~conference)
    elif segment == "conference":
        selected = frame.filter(regular & conference)
    elif segment == "playoffs":
        selected = frame.filter(postseason)
    elif segment == "conference_tournament":
        selected = frame.filter(conference_tournament)
    elif segment == "ncaa_tournament":
        recorded = pl.col("tournament_id").cast(pl.Int64, strict=False) == 22 if "tournament_id" in frame.columns else pl.lit(False)
        selected = frame.filter((phase == 3) & (recorded | headline.str.contains(NCAA_TOURNAMENT)))
    elif segment == "nit":
        recorded = pl.col("tournament_id").cast(pl.Int64, strict=False) == 21 if "tournament_id" in frame.columns else pl.lit(False)
        selected = frame.filter((phase == 3) & (recorded | headline.str.contains(NIT)))
    elif segment == "opening_month":
        season_games = frame.filter(regular)
        first = season_games.get_column("game_date").min()
        selected = season_games.filter(pl.col("game_date") < first + timedelta(days=30)) if first else season_games.head(0)
    else:
        return set()
    return set(selected.get_column("game_id").cast(pl.String).drop_nulls().to_list())


# Team code columns the engine reads, and the team id column that replaces each one.
TEAM_CODE_COLUMNS = {
    "team_abbreviation": "team_id",
    "opponent_team_abbreviation": "opponent_team_id",
    "home_team_abbrev": "home_team_id",
    "away_team_abbrev": "away_team_id",
}


def id_coded(frame: pl.DataFrame) -> pl.DataFrame:
    """Rewrite team code columns to ESPN team ids (keeping the recorded code as ``<column>_code``)."""
    if frame.is_empty():
        return frame
    columns = set(frame.columns)
    expressions = []
    for code, team_id in TEAM_CODE_COLUMNS.items():
        if team_id not in columns:
            continue
        if code in columns and f"{code}_code" not in columns:
            expressions.append(pl.col(code).alias(f"{code}_code"))
        expressions.append(pl.col(team_id).cast(pl.String).str.replace(r"\.0$", "").alias(code))
    return frame.with_columns(expressions) if expressions else frame


class TeamDirectory:
    """Division I teams with their conference and recorded names, gathered from the synced season files."""

    def __init__(self) -> None:
        self.teams: dict[str, dict[str, str]] = {}
        self._by_code: dict[str, set[str]] = {}

    def add(self, team_id: Any, *, name: str | None = None, code: str | None = None, conference: str | None = None,
            conference_id: str | None = None, division_one: bool = False) -> None:
        key = identifier(team_id)
        if not key:
            return
        entry = self.teams.setdefault(key, {"value": key, "division_one": ""})
        for field, value in (("label", name), ("code", code), ("conference", conference), ("conference_id", conference_id)):
            if value and not entry.get(field):
                entry[field] = str(value)
        if division_one:
            entry["division_one"] = "1"
        if code:
            self._by_code.setdefault(str(code).upper(), set()).add(key)

    def canonical(self, value: Any) -> str | None:
        """A Division I team id for a recorded id, or for a code or name that names exactly one D-I team."""
        token = identifier(value)
        if not token:
            return None
        entry = self.teams.get(token)
        if entry is not None:
            return token if entry["division_one"] else None
        matches = {team for team in self._by_code.get(token.upper(), set()) if self.teams[team]["division_one"]}
        if len(matches) == 1:
            return next(iter(matches))
        for key, entry in self.teams.items():
            if entry["division_one"] and entry.get("label", "").upper() == token.upper():
                return key
        return None

    def label(self, team_id: str) -> str:
        entry = self.teams.get(identifier(team_id), {})
        return entry.get("label") or entry.get("code") or str(team_id)

    def options(self) -> list[TeamOption]:
        rows = [entry for entry in self.teams.values() if entry["division_one"]]
        return [TeamOption(value=entry["value"], label=entry.get("label") or entry.get("code") or entry["value"],
                           group=entry.get("conference"))
                for entry in sorted(rows, key=lambda item: (item.get("label") or item["value"]).lower())]


def _conference_names(standings: pl.DataFrame) -> dict[str, str]:
    """team id -> conference name from standings (each D-I team is listed under its conference)."""
    if standings.is_empty() or not {"team_id", "group_name"} <= set(standings.columns):
        return {}
    rows = standings.select(pl.col("team_id").cast(pl.String), pl.col("group_name").cast(pl.String)).unique()
    rows = rows.filter(~pl.col("group_name").str.contains(r"(?i)crown|tournament|invitational|classic"))
    return {identifier(team): name for team, name in rows.iter_rows()}


def build_directory(frames: dict[str, dict[int, pl.DataFrame]], seasons: set[int] | None = None) -> TeamDirectory:
    directory = TeamDirectory()
    selected = seasons or {season for per_season in frames.values() for season in per_season}
    for season in sorted(selected, reverse=True):  # the newest name and conference win
        names = _conference_names(frames.get("standings", {}).get(season, pl.DataFrame()))
        conferences = frames.get("conferences", {}).get(season, pl.DataFrame())
        if not conferences.is_empty() and "team_id" in conferences.columns:
            by_conference: dict[str, Counter] = {}
            for row in conferences.iter_rows(named=True):
                conference_id = row.get("conference_id")
                name = names.get(identifier(row["team_id"]))
                if conference_id and name:
                    by_conference.setdefault(conference_id, Counter())[name] += 1
            for row in conferences.iter_rows(named=True):
                conference_id = row.get("conference_id")
                conference = (by_conference[conference_id].most_common(1)[0][0] if conference_id in by_conference
                              else str(conference_id or "").split(":")[-1].replace("-", " ").title() or None)
                directory.add(row["team_id"], name=row.get("team_name"), conference=conference, conference_id=conference_id,
                              division_one=True)
        elif names:
            for team_id, conference in names.items():
                directory.add(team_id, conference=conference, division_one=True)
        for dataset in ("team_boxscores", "standings"):
            frame = frames.get(dataset, {}).get(season, pl.DataFrame())
            if frame.is_empty() or "team_id" not in frame.columns:
                continue
            name_column = next((c for c in ("team_display_name", "team_location") if c in frame.columns), None)
            code_column = next((c for c in ("team_abbreviation_code", "team_abbreviation") if c in frame.columns), None)
            subset = [c for c in ("team_id", name_column, code_column) if c]
            for row in frame.select(subset).unique().iter_rows(named=True):
                directory.add(row["team_id"], name=row.get(name_column) if name_column else None,
                              code=row.get(code_column) if code_column else None)
    return directory


def college_league(rules: BasketballRules, directory: TeamDirectory, label: str) -> BasketballLeague:
    return BasketballLeague(
        rules=rules, label=label, short_label="NCAA", canonical_team=directory.canonical, segments=COLLEGE_SEGMENTS,
        segment_ids=college_segment_ids, league_scope="Division I teams; non-Division I opponents excluded",
        team_label=directory.label,
    )


class CollegeBasketballPlugin(NBAPlugin):
    """The NBA engine with college rules, segments, metrics and team identity."""

    players_keyed_by_id = True

    def __init__(self, league: CollegeLeague = MENS, rules: BasketballRules | None = None) -> None:
        self.college = league
        self.rules = rules or (MBB_RULES if league.sport_id == "mbb" else WBB_RULES)
        self.sport_id = league.sport_id
        self.display_name = league.label
        self.datasets = dataset_definitions(league)
        self.directory = TeamDirectory()

    @property
    def league_label(self) -> str:
        return self.college.label.lower().replace("men's college", "college").replace("women's college", "women's college")

    def league(self, directory: TeamDirectory | None = None) -> BasketballLeague:
        return college_league(self.rules, directory or self.directory, self.league_label)

    @staticmethod
    def _offers_metric(metric: str) -> bool:
        return metric in COLLEGE_METRICS

    def required_play_by_play_columns(self, request: AnalysisRequest) -> set[str]:
        return super().required_play_by_play_columns(request) | {
            "start_period_seconds_remaining", "team_fouls_period", "in_penalty", "ft_trip_kind", "is_clutch"}

    def required_supplemental_datasets(self, request: AnalysisRequest) -> set[str]:
        selected = {"schedules", "team_boxscores", "conferences", "standings"}
        if request.subject is not None and request.subject.type == "player":
            selected.add("player_boxscores")
        if request.analysis_domain == "published" or any(metric in PUBLISHED_STATS for metric in request.metrics):
            selected.add("team_season_stats" if request.subject is None or request.subject.type == "team" else "player_season_stats")
        return selected

    def tools(self) -> list[ToolDefinition]:
        excluded = {"analyze_lineup_performance"}
        rewritten = []
        for tool in super().tools():
            if tool.name in excluded:
                continue
            description = (tool.description.replace("(30 franchises; exhibition teams excluded)", "(Division I teams)")
                           .replace("back-to-backs", "games on consecutive days").replace("quarter,", "half,")
                           .replace(", using NBA Stats recorded distances when they cover every game", "")
                           .replace("NBA", "college basketball"))
            rewritten.append(tool.model_copy(update={"description": description}))
        return rewritten

    def analysis_options(self, manifests: list[DatasetManifest], context: Any = None) -> AnalysisOptions:
        context = context if isinstance(context, dict) else {}
        directory = build_directory({name: context.get(name, {}) for name in ("conferences", "standings", "team_boxscores")})
        self.directory = directory
        box_seasons = sorted({item.season for item in manifests if item.dataset == "team_boxscores"})
        seasons_by_dataset = {name: list(available_seasons(name, definition)) for name, definition in self.datasets.items()}
        with using_league(self.league(directory)):
            base = super().analysis_options(manifests, {"schedules": context.get("schedules", {})})
        metrics = [MetricOption(**{**metric.model_dump(), "available_seasons": box_seasons})
                   for metric in base.metrics if metric.value in COLLEGE_METRICS]
        return base.model_copy(update={
            "data_setup": base.data_setup.model_copy(update={
                "label": "College basketball essentials",
                "description": "Box scores and schedules for every Division I game. Play-by-play downloads only when an analysis needs it.",
                "required_datasets": ["schedules", "team_boxscores", "player_boxscores", "standings", "conferences"],
                "descriptions": {name: self.datasets[name].description
                                 for name in ("schedules", "team_boxscores", "player_boxscores", "standings", "conferences")},
            }),
            "teams": directory.options(),
            "available_seasons": box_seasons,
            "syncable_seasons": sorted({season for seasons in seasons_by_dataset.values() for season in seasons
                                        if season >= self.college.first_season}, reverse=True),
            "metrics": metrics,
            "default_metrics": DEFAULTS["offense"],
            "analysis_domains": DOMAINS,
            "default_metrics_by_domain": DEFAULTS,
            "split_dimensions": [SplitDimensionOption(value=value, label=label, description=description, available_seasons=box_seasons)
                                 for value, (label, description) in COLLEGE_SPLITS.items()],
            "comparison_windows": [
                window if window.value != "season_segments" else ComparisonWindowOption(
                    value="season_segments", label="Season segments",
                    description="Compare non-conference play, conference play and the postseason within or across seasons.")
                for window in base.comparison_windows if window.value != "before_after_milestone"
            ],
            "syncable_datasets": list(self.datasets),
            "dataset_min_seasons": {name: definition.minimum for name, definition in self.datasets.items()},
            "dataset_available_seasons": seasons_by_dataset,
            "season_segments": COLLEGE_SEGMENTS,
            "optional_capabilities": {"live_nba_stats": False, "lineups": False, "possession_evidence": False},
        })

    def explain_metric(self, metric: str) -> MetricDefinition:
        if metric.strip().lower() not in COLLEGE_METRICS:
            raise ValueError(f"unsupported college basketball metric {metric!r}")
        with using_league(self.league()):
            definition = super().explain_metric(metric)
        return definition.model_copy(update={
            "qualifying_plays": "Completed games in the selected season segment and subject scope.",
            "limitations": [item.replace("0.44 × FTA", "0.44 × FTA (the NBA coefficient, kept so college and NBA "
                                                         "ratings compare on one scale)") for item in definition.limitations],
        })

    def resolve_team(self, team: str) -> str:
        return identifier(team.strip())

    @staticmethod
    def _selected_metrics(request: AnalysisRequest) -> list[str]:
        if request.metrics:
            return [metric.replace("_per_36", "_per_40") for metric in request.metrics]
        subject_type = request.subject.type if request.subject else "team"
        defaults = DEFAULTS.get(request.analysis_domain, DEFAULTS["offense"])
        return [name for name in defaults if subject_type in METRICS[name][3]] or defaults

    @staticmethod
    def _splits(request: AnalysisRequest) -> list[str]:
        unknown = sorted(set(request.splits) - set(COLLEGE_SPLITS))
        if unknown:
            raise ValueError(f"unsupported college basketball split dimensions: {unknown}")
        return NBAPlugin._splits(request)

    @staticmethod
    def _with_schedule_context(frames: dict[int, pl.DataFrame], schedules: dict[int, pl.DataFrame]) -> dict[int, pl.DataFrame]:
        """Attach neutral-site and conference flags from the schedule to box-score rows."""
        enriched = {}
        for season, frame in frames.items():
            schedule = schedules.get(season, pl.DataFrame())
            wanted = [c for c in ("neutral_site", "conference_competition") if c in schedule.columns and c not in frame.columns]
            if frame.is_empty() or "game_id" not in frame.columns or not wanted or "game_id" not in schedule.columns:
                enriched[season] = frame
                continue
            flags = schedule.select(pl.col("game_id").cast(pl.String), *wanted).unique("game_id")
            enriched[season] = frame.with_columns(pl.col("game_id").cast(pl.String)).join(flags, on="game_id", how="left")
        return enriched

    def resolve_players(self, query: str, sources) -> list:
        # Box scores carry college team abbreviations; players are listed under ESPN team ids like teams are,
        # and only on Division I teams once the team directory has loaded with the analysis options.
        league = self.league()
        if not self.directory.teams:
            league = replace(league, canonical_team=lambda value: identifier(value) if str(identifier(value) or "").isdigit() else None)
        with using_league(league):
            return super().resolve_players(query, ((season, id_coded(frame)) for season, frame in sources))

    def game_events(self, frame: pl.DataFrame, manifest: DatasetManifest,
                    supplemental: dict[str, dict[int, pl.DataFrame]]) -> list:
        with using_league(self.league()):
            return super().game_events(id_coded(frame), manifest, supplemental)

    def analyze(
            self,
            request: AnalysisRequest,
            datasets: dict[int, pl.DataFrame],
            manifests: dict[int, DatasetManifest],
            supplemental: dict[str, dict[int, pl.DataFrame]] | None = None,
            supplemental_manifests: dict[str, dict[int, DatasetManifest]] | None = None,
    ) -> NBAAnalysisResult:
        supplemental = {name: {season: id_coded(frame) for season, frame in per_season.items()}
                        for name, per_season in (supplemental or {}).items()}
        schedules = supplemental.get("schedules", {})
        for name in ("team_boxscores", "player_boxscores"):
            if name in supplemental:
                supplemental[name] = self._with_schedule_context(supplemental[name], schedules)
        directory = build_directory(supplemental)
        request = self._college_request(request, directory)
        with using_league(self.league(directory)):
            result = super().analyze(request, {season: id_coded(frame) for season, frame in datasets.items()}, manifests,
                                     supplemental, supplemental_manifests)
        caveats = [item for item in result.caveats if "milestone dates" not in item]
        caveats.append("College teams are matched by ESPN team id; league ranks compare Division I teams only.")
        thin = sorted({season for season, frame in supplemental.get("team_boxscores", {}).items()
                       if not frame.is_empty() and "game_id" in frame.columns and frame["game_id"].n_unique() < 1000})
        if thin:
            caveats.append(f"The {', '.join(map(str, thin))} source files hold only a small share of that season's games, "
                           "so results for those seasons describe a partial schedule.")
        return NBAAnalysisResult(result.aggregate_evidence, result.play_evidence, result.charts, result.executions, caveats)

    @staticmethod
    def _college_request(request: AnalysisRequest, directory: TeamDirectory) -> AnalysisRequest:
        """Resolve a subject given as a school code or name to its ESPN team id, and per-36 metrics to per-40."""
        updates: dict[str, Any] = {}
        subject = request.subject
        if subject is not None:
            changes = {}
            if subject.type == "team" and (team := directory.canonical(subject.id)) and team != subject.id:
                changes["id"] = team
            if subject.team_id and (team := directory.canonical(subject.team_id)) and team != subject.team_id:
                changes["team_id"] = team
            if changes:
                updates["subject"] = subject.model_copy(update=changes)
        if any("_per_36" in metric for metric in request.metrics):
            updates["metrics"] = [metric.replace("_per_36", "_per_40") for metric in request.metrics]
        return request.model_copy(update=updates) if updates else request
