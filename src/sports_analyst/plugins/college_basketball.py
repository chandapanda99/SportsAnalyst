"""College basketball analysis on the shared basketball engine (NBA plugin), with college rules and identity.

Teams are identified by their ESPN team id: college abbreviations repeat across schools (two "PSC"s in 2025-26),
so before the engine runs, every team code column is rewritten to the team id and the recorded code is kept under
``*_code``. Division I membership and conferences come from the SportsDataverse conference file; standings name
the conferences. Men's (``MENS``, ``MBB_RULES``) and women's (``WOMENS``, ``WBB_RULES``) share this code.
"""

from __future__ import annotations

import logging
import statistics
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import polars as pl

from sports_analyst.datasets.college_basketball import MENS, CollegeLeague, available_seasons, dataset_definitions
from sports_analyst.models import (
    AggregateEvidence,
    AnalysisOptions,
    AnalysisRequest,
    ComparisonWindowOption,
    DatasetManifest,
    MetricDefinition,
    MetricOption,
    SplitDimensionOption,
    TeamOption,
    ToolDefinition,
    ToolExecutionRecord,
    stable_id,
)
from sports_analyst.plugins.basketball import MBB_RULES, WBB_RULES, BasketballLeague, BasketballRules, using_league
from sports_analyst.plugins.college_game_states import (
    BONUS_COLUMNS,
    FOUL_TROUBLE_COLUMNS,
    bonus_trips,
    event_states,
    foul_trouble,
)
from sports_analyst.plugins.college_resume import (
    RESUME_METRICS,
    TOURNAMENT_KINDS,
    resume_row,
    roster_continuity,
    season_resume_as_of,
    tournament_runs,
    window_end,
)
from sports_analyst.plugins.nba import (
    DEFAULTS as NBA_DEFAULTS,
)
from sports_analyst.plugins.nba import (
    DOMAINS as NBA_DOMAINS,
)
from sports_analyst.plugins.nba import (
    GAME_STATE_METRICS,
    METRICS,
    PER_36,
    PUBLISHED_STATS,
    SPLIT_DIMENSIONS,
    NBAAnalysisResult,
    NBAPlugin,
    _effective_segment,
    _metric,
    _window_segment,
)
from sports_analyst.plugins.nba_context import identifier
from sports_analyst.plugins.nba_segments import DATE_SEGMENT_PREFIX, date_bounds, segment_game_ids

# Box-score metrics the college files support; per-36 rates become per-40. Lineup ratings, on-court defense and
# plus/minus come from NCAA lineup stints (2010 onward), which ESPN's college box scores do not record.
UNSUPPORTED = {"published_minutes_per_game", *PER_36}
LINEUP_METRICS = frozenset({"plus_minus_per_game", "lineup_net_rating", "lineup_off_rating", "lineup_def_rating",
                            "on_court_defensive_rating"})
LINEUP_FIRST_SEASON = 2010
COLLEGE_METRICS = [name for name in METRICS if name not in UNSUPPORTED]
DOMAIN_DESCRIPTIONS = {
    "defense": "Team: opponent scoring and defensive efficiency. Player: steals, blocks, defensive boards and fouls per 40 "
               "minutes, and on-court defensive rating (2010 onward).",
    "impact": "Plus/minus and lineup net rating from NCAA lineup stints (2010 onward).",
    "lineups": "Five-player-unit ratings from NCAA lineup stints (2010 onward).",
}
DOMAINS = [{**domain, "description": DOMAIN_DESCRIPTIONS.get(domain["value"], domain["description"])} for domain in NBA_DOMAINS]
DOMAINS.insert(next(index for index, domain in enumerate(DOMAINS) if domain["value"] == "turnovers") + 1, {
    "value": "fouls", "label": "Fouls and bonus", "subject_type": "both",
    "description": "Team: bonus free-throw trips earned and given, 1-and-1 front ends and the double bonus. Player: foul trouble "
                   "and the minutes sat because of it. From play-by-play."})
DOMAINS.extend([
    {"value": "resume", "label": "Résumé and tournament", "subject_type": "team",
     "description": "Adjusted efficiency, a NET-style rank, strength of schedule, quad records and wins above bubble as of the end "
                    "of each window, plus conference tournament and postseason runs."},
    {"value": "roster", "label": "Roster continuity", "subject_type": "team",
     "description": "How much of the season's minutes came from returning players, transfers and newcomers, and who left."},
])
DEFAULTS = {
    domain: [name.replace("_per_36", "_per_40") for name in metrics if name.replace("_per_36", "_per_40") in COLLEGE_METRICS]
    for domain, metrics in NBA_DEFAULTS.items()
}
DEFAULTS["resume"] = ["win_pct", "net_rating", "offensive_rating", "defensive_rating"]
DEFAULTS["roster"] = ["win_pct", "net_rating", "effective_fg_pct", "turnover_rate"]
DEFAULTS["fouls"] = ["bonus_trips_per_game", "one_and_one_front_end_pct", "double_bonus_trips_per_game", "opponent_bonus_trips_per_game",
                     "foul_trouble_game_pct", "foul_trouble_minutes_per_game", "fouls_per_40"]
CLUTCH_DESCRIPTION = MBB_RULES.clutch_description()
COLLEGE_SPLITS = {
    **{name: value for name, value in SPLIT_DIMENSIONS.items() if name not in {"period", "clutch", "home_away", "rest"}},
    "home_away": ("Home / away / neutral", "Compare home, road and neutral-site games."),
    "rest": ("Rest", "Compare games on consecutive days, one day of rest, and two or more days of rest."),
    "period": ("Half", "Compare field-goal efficiency by half or overtime."),
    "clutch": ("Clutch time", f"{CLUTCH_DESCRIPTION}."),
}

logger = logging.getLogger(__name__)

NCAA_TOURNAMENT = r"(?i)NCAA (?:Men's|Women's|Division I)? ?Basketball Championship|NCAA Tournament|March Madness"
NIT = r"(?i)^W?NIT\b|National Invitation"  # the women's event is the WNIT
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
    if "play_id" in columns and "play_source_id" not in columns:
        # ESPN college play ids run to 18 digits, past what a float or a browser number holds exactly. Events are
        # renumbered by their place in the game (the source's repaired order where recorded), keeping the source id.
        # Both count from 1 (order_index from 0), so a game fetched on its own keeps the season file's numbers.
        order = next(((name, base) for name, base in (("order_index", 1), ("game_play_number", 0)) if name in columns), None)
        if order:
            expressions += [pl.col("play_id").alias("play_source_id"),
                            (pl.col(order[0]).cast(pl.Int64, strict=False) + order[1]).cast(pl.String).alias("play_id")]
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


def with_event_states(events: list, pbp: pl.DataFrame, rules) -> list:
    """Events with team fouls, bonus state and player fouls attached where their game's play-by-play records them."""
    states = event_states(pbp, rules)
    codes: dict[str, dict[str, str | None]] = {}
    if {"game_id", "home_team_abbrev_code", "away_team_abbrev_code"} <= set(pbp.columns):
        for row in pbp.select(pl.col("game_id").cast(pl.String), "home_team_abbrev_code", "away_team_abbrev_code").unique(
                "game_id").iter_rows(named=True):
            codes[row["game_id"]] = {"home_team_code": row["home_team_abbrev_code"] or None,
                                     "away_team_code": row["away_team_abbrev_code"] or None}
    attached = []
    for event in events:
        update = {**codes.get(str(event.game_id), {}), **states.get((str(event.game_id), int(event.play_id or 0)), {})}
        if update and event.visualization is not None:
            event = event.model_copy(update={"visualization": event.visualization.model_copy(update=update)})
        attached.append(event)
    return attached


def season_conferences(supplemental: dict[str, dict[int, pl.DataFrame]], season: int) -> dict[str, tuple[str, str]]:
    """team id -> (conference id, conference name) for one season, so realignment never mixes seasons."""
    frame = supplemental.get("conferences", {}).get(season, pl.DataFrame())
    if frame.is_empty() or not {"team_id", "conference_id"} <= set(frame.columns):
        return {}
    names = _conference_names(supplemental.get("standings", {}).get(season, pl.DataFrame()))
    members = {}
    for team, conference in frame.select(pl.col("team_id").cast(pl.String), pl.col("conference_id").cast(pl.String)).iter_rows():
        if (team := identifier(team)) and conference:
            members[team] = (conference, names.get(team) or f"Conference {conference}")
    return members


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


def lineup_units(stints: pl.DataFrame) -> pl.DataFrame:
    """Per-unit minutes, possessions and ratings per 100 possessions, in the shape the NBA lineup analysis reads."""
    def rating(points: str, possessions: str) -> pl.Expr:
        return pl.when(pl.col(possessions) > 0).then(100 * pl.col(points) / pl.col(possessions))

    return (stints.drop_nulls("group_id")
            .group_by("team_id", "group_id")
            .agg(pl.col("group_name").first(), pl.col("minutes").sum().alias("min"), pl.col("poss").sum().cast(pl.Float64),
                 pl.col("pts").sum(), pl.col("opp_pts").sum(), pl.col("opp_poss").sum())
            .with_columns(rating("pts", "poss").alias("off_rating"), rating("opp_pts", "opp_poss").alias("def_rating"))
            .with_columns((pl.col("off_rating") - pl.col("def_rating")).alias("net_rating"))
            .rename({"team_id": "team_abbreviation"})
            .sort("poss", descending=True))


def with_plus_minus(player_box: pl.DataFrame, stints: pl.DataFrame, team_box: pl.DataFrame) -> tuple[pl.DataFrame, float | None]:
    """Each player's plus/minus per game from lineup stints, only for team games whose stints are complete.

    A team game counts when its stints cover at least 40 minutes and their plus/minus sums to the final margin in the
    box score; other games keep a missing plus/minus. Returns the frame and the share of team games that counted.
    """
    needed = {"game_id", "team_id", "minutes", "plus_minus"}
    if player_box.is_empty() or stints.is_empty() or not needed <= set(stints.columns) or team_box.is_empty() \
            or not {"game_id", "team_id", "team_score", "opponent_team_score"} <= set(team_box.columns):
        return player_box, None
    margins = team_box.select(pl.col("game_id").cast(pl.String), pl.col("team_id").cast(pl.String),
                              (pl.col("team_score").cast(pl.Int64) - pl.col("opponent_team_score").cast(pl.Int64)).alias("_margin"))
    totals = (stints.drop_nulls("game_id").group_by("game_id", "team_id")
              .agg(pl.col("minutes").sum().alias("_minutes"), pl.col("plus_minus").sum().alias("_net"))
              .join(margins, on=["game_id", "team_id"], how="inner"))
    if totals.is_empty():
        return player_box, None
    complete = totals.filter((pl.col("_minutes") >= 39.9) & (pl.col("_net") == pl.col("_margin"))).select("game_id", "team_id")
    share = complete.height / totals.height
    on_court = pl.concat([
        stints.join(complete, on=["game_id", "team_id"], how="semi").select("game_id", pl.col(f"athlete_id_{index}").alias("athlete_id"),
                                                                             "plus_minus")
        for index in range(1, 6)
    ]).drop_nulls("athlete_id").group_by("game_id", "athlete_id").agg(pl.col("plus_minus").sum())
    box = player_box.drop("plus_minus") if "plus_minus" in player_box.columns else player_box
    box = box.with_columns(pl.col("game_id").cast(pl.String), pl.col("athlete_id").cast(pl.String))
    played = (pl.col("minutes").cast(pl.Float64, strict=False).fill_null(0) > 0) if "minutes" in box.columns else pl.lit(True)
    box = box.with_columns(pl.col("team_id").cast(pl.String))
    keyed = box.join(complete.with_columns(pl.lit(True).alias("_full")), on=["game_id", "team_id"], how="left")
    enriched = keyed.join(on_court, on=["game_id", "athlete_id"], how="left")
    # A player who played in a complete game but never appears in a matched stint stays missing; one who did not play is 0.
    enriched = enriched.with_columns(
        pl.when(pl.col("_full").is_null()).then(None)
        .when(~played).then(pl.lit(0, dtype=pl.Int64))
        .otherwise(pl.col("plus_minus")).alias("plus_minus")).drop("_full")
    return enriched, share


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
            "start_period_seconds_remaining", "team_fouls_period", "in_penalty", "ft_trip_kind", "is_clutch",
            # Bonus trips and foul trouble (see college_game_states).
            "is_free_throw", "ft_trip_id", "ft_number", "is_foul", "foul_player_id", "scoring_play", "sequence_number",
            "type_text", "text", "athlete_id_1", "clock_display_value", "period_number", "team_id"}

    def required_supplemental_datasets(self, request: AnalysisRequest) -> set[str]:
        selected = {"schedules", "team_boxscores", "conferences", "standings"}
        player = request.subject is not None and request.subject.type == "player"
        if player:
            selected.add("player_boxscores")
        if request.analysis_domain in {"lineups", "impact"} or (player and request.analysis_domain == "defense") \
                or any(metric in LINEUP_METRICS for metric in request.metrics):
            selected.update({"lineups", "player_boxscores"})
        if request.analysis_domain == "roster":
            selected.add("player_boxscores")  # and the season before each window's, loaded as previous_player_boxscores
        if request.analysis_domain == "published" or any(metric in PUBLISHED_STATS for metric in request.metrics):
            selected.add("team_season_stats" if request.subject is None or request.subject.type == "team" else "player_season_stats")
        return selected

    def tools(self) -> list[ToolDefinition]:
        rewritten = []
        for tool in super().tools():
            description = (tool.description.replace("(30 franchises; exhibition teams excluded)", "(Division I teams)")
                           .replace("back-to-backs", "games on consecutive days").replace("quarter,", "half,")
                           .replace(", using NBA Stats recorded distances when they cover every game", "")
                           .replace("from the NBA Stats aggregate or rebuilt from play-by-play", "from NCAA lineup stints")
                           .replace("NBA", "college basketball"))
            rewritten.append(tool.model_copy(update={"description": description}))
        return rewritten

    def _offered(self, metric: str) -> bool:
        """Women's bonus is always two shots, so the one-and-one and double-bonus splits do not apply."""
        return self.rules.one_and_one or ("one_and_one" not in metric and "double_bonus" not in metric)

    def analysis_options(self, manifests: list[DatasetManifest], context: Any = None) -> AnalysisOptions:
        context = context if isinstance(context, dict) else {}
        directory = build_directory({name: context.get(name, {}) for name in ("conferences", "standings", "team_boxscores")})
        self.directory = directory
        box_seasons = sorted({item.season for item in manifests if item.dataset == "team_boxscores"})
        seasons_by_dataset = {name: list(available_seasons(name, definition)) for name, definition in self.datasets.items()}
        with using_league(self.league(directory)):
            base = super().analysis_options(manifests, {"schedules": context.get("schedules", {})})
        lineup_seasons = [season for season in box_seasons if season >= LINEUP_FIRST_SEASON]
        metrics = [MetricOption(**{**metric.model_dump(),
                                   "available_seasons": lineup_seasons if metric.value in LINEUP_METRICS else box_seasons})
                   for metric in base.metrics if metric.value in COLLEGE_METRICS and self._offered(metric.value)]
        defaults = {domain: [metric for metric in values if self._offered(metric)] for domain, values in DEFAULTS.items()}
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
            "default_metrics_by_domain": defaults,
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
            "optional_capabilities": {"live_nba_stats": False, "lineups": True, "possession_evidence": False},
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
            players = super().resolve_players(query, ((season, id_coded(frame)) for season, frame in sources))
        # Box scores carry no plus/minus; lineup-based domains follow the seasons the player logged minutes from 2010 on.
        for player in players:
            played = [season for season in player.seasons_by_domain.get("lineups", []) if season >= LINEUP_FIRST_SEASON]
            player.seasons_by_domain.update({"lineups": played, "impact": played})
        return players

    def game_events(self, frame: pl.DataFrame, manifest: DatasetManifest,
                    supplemental: dict[str, dict[int, pl.DataFrame]]) -> list:
        frame = id_coded(frame)
        with using_league(self.league()):
            events = super().game_events(frame, manifest, supplemental)
        return with_event_states(events, frame, self.rules)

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
        datasets = {season: id_coded(frame) for season, frame in datasets.items()}
        if request.analysis_domain == "fouls" or any(metric in GAME_STATE_METRICS for metric in request.metrics):
            self._attach_game_states(request, datasets, supplemental)
        verified: dict[int, float] = {}
        if supplemental.get("lineups") and "player_boxscores" in supplemental:
            for season, frame in supplemental["player_boxscores"].items():
                stints = supplemental["lineups"].get(season, pl.DataFrame())
                team_box = supplemental.get("team_boxscores", {}).get(season, pl.DataFrame())
                supplemental["player_boxscores"][season], share = with_plus_minus(frame, stints, team_box)
                if share is not None:
                    verified[season] = share
        with using_league(self.league(directory)):
            result = super().analyze(request, datasets, manifests, supplemental, supplemental_manifests)
        caveats = [item.replace("rebuilt from play-by-play substitutions", "taken from NCAA lineup stints")
                   .replace("of periods resolved a full five for both teams, and unresolved periods are excluded",
                            "of stint minutes matched all five players to ESPN ids; the rest are excluded")
                   .replace("needs the NBA Stats lineup package or play-by-play with box-score starters", "needs NCAA lineup stints")
                   for item in result.caveats if "milestone dates" not in item]
        caveats.append("College teams are matched by ESPN team id; league ranks compare Division I teams only.")
        uses_lineups = request.analysis_domain in {"lineups", "impact"} or any(
            item.metric in LINEUP_METRICS for item in result.aggregate_evidence)
        if uses_lineups:
            caveats.append("Lineups and plus/minus come from SportsDataverse's NCAA lineup stints, matched to ESPN games and players "
                           "by name. Stints exist only where the NCAA play-by-play recorded all ten players on the floor.")
        if verified and any(item.metric == "plus_minus_per_game" for item in result.aggregate_evidence):
            shares = ", ".join(f"{season}: {share:.0%}" for season, share in sorted(verified.items()))
            caveats.append("Plus/minus counts only games whose recorded stints cover the whole game and add up to the final margin "
                           f"({shares} of team games); other games are left out rather than estimated.")
        metrics = {item.metric for item in result.aggregate_evidence}
        if metrics & set(RESUME_METRICS):
            caveats.append("Résumé figures (adjusted ratings, NET-style rank, strength of schedule, quadrant records, wins above "
                           "bubble, RPI) are recomputed by SportsDataverse from Division I results through the day after each "
                           "window's last game. The NET-style rank is an estimate, not the NCAA's official NET, and quadrants "
                           "use that estimate.")
        if any("_minutes_pct" in metric for metric in metrics):
            caveats.append("Roster continuity compares ESPN box-score minutes with the season before: a transfer played for another "
                           "Division I team last season; new players include freshmen, players from outside Division I, and "
                           "players who logged no box-score minutes last season.")
        thin = sorted({season for season, frame in supplemental.get("team_boxscores", {}).items()
                       if not frame.is_empty() and "game_id" in frame.columns and frame["game_id"].n_unique() < 1000})
        if thin:
            caveats.append(f"The {', '.join(map(str, thin))} source files hold only a small share of that season's games, "
                           "so results for those seasons describe a partial schedule.")
        aggregate_evidence = result.aggregate_evidence
        if not self.rules.one_and_one:  # women's bonus is always two shots: no one-and-one or double-bonus split
            aggregate_evidence = [item for item in aggregate_evidence
                                  if "one_and_one" not in item.metric and "double_bonus" not in item.metric]
        play_evidence = result.play_evidence
        for season, frame in datasets.items():
            games = {item.game_id for item in play_evidence if item.season == season}
            if games and "game_id" in frame.columns:
                cited = frame.filter(pl.col("game_id").cast(pl.String).is_in(list(games)))
                play_evidence = with_event_states(play_evidence, cited, self.rules)
        return NBAAnalysisResult(aggregate_evidence, play_evidence, result.charts, result.executions, caveats)

    def _attach_game_states(self, request: AnalysisRequest, datasets: dict[int, pl.DataFrame],
                            supplemental: dict[str, dict[int, pl.DataFrame]]) -> None:
        """Add bonus-trip counts to team box scores and foul trouble to player box scores, for games with play-by-play.

        Games the play-by-play covers get zeros where nothing happened; games it does not cover stay missing.
        """
        for season, pbp in datasets.items():
            if pbp.is_empty() or "game_id" not in pbp.columns:
                continue
            covered = pbp.select(pl.col("game_id").cast(pl.String)).unique().with_columns(pl.lit(True).alias("_covered"))
            team_box = supplemental.get("team_boxscores", {}).get(season)
            if team_box is not None and not team_box.is_empty():
                trips = bonus_trips(pbp, self.rules)
                own = team_box.drop([c for c in (*BONUS_COLUMNS, *(f"opp_{c}" for c in BONUS_COLUMNS)) if c in team_box.columns])
                own = own.with_columns(pl.col("game_id").cast(pl.String), pl.col("team_id").cast(pl.String),
                                       pl.col("opponent_team_id").cast(pl.String))
                own = (own.join(trips, on=["game_id", "team_id"], how="left")
                       .join(trips.rename({c: f"opp_{c}" for c in BONUS_COLUMNS}).rename({"team_id": "opponent_team_id"}),
                             on=["game_id", "opponent_team_id"], how="left")
                       .join(covered, on="game_id", how="left"))
                filled = [*BONUS_COLUMNS, *(f"opp_{c}" for c in BONUS_COLUMNS)]
                supplemental["team_boxscores"][season] = own.with_columns(
                    [pl.when(pl.col("_covered")).then(pl.col(c).fill_null(0)).alias(c) for c in filled]).drop("_covered")
            player_box = supplemental.get("player_boxscores", {}).get(season)
            if player_box is None or player_box.is_empty() or request.subject is None or request.subject.type != "player":
                continue
            box = player_box.with_columns(pl.col("game_id").cast(pl.String), pl.col("athlete_id").cast(pl.String))
            box = box.drop([c for c in FOUL_TROUBLE_COLUMNS if c in box.columns])
            games = set(box.filter(pl.col("athlete_id") == identifier(request.subject.id))["game_id"].to_list())
            trouble = foul_trouble(pbp, self.rules, games)
            played = (pl.col("minutes").cast(pl.Float64, strict=False).fill_null(0) > 0) if "minutes" in box.columns else pl.lit(True)
            box = box.join(trouble, on=["game_id", "athlete_id"], how="left").join(covered, on="game_id", how="left")
            supplemental["player_boxscores"][season] = box.with_columns(
                [pl.when(pl.col("_covered") & played).then(pl.col(c).fill_null(0)).alias(c) for c in FOUL_TROUBLE_COLUMNS]
            ).drop("_covered")

    def _league_context(
            self,
            request: AnalysisRequest,
            comparison: pl.DataFrame,
            supplemental: dict[str, dict[int, pl.DataFrame]],
            manifest_ids: list[str],
            metrics: list[str],
            started_at: datetime,
    ) -> tuple[list[AggregateEvidence], list[Any]]:
        """Division I ranks from the NBA engine, plus the team's rank within its own conference for that season."""
        evidence, executions = super()._league_context(request, comparison, supplemental, manifest_ids, metrics, started_at)
        target = identifier(request.subject.id if request.subject else request.scope.team)
        windows = {"baseline": request.scope.baseline, "comparison": request.scope.comparison}
        peers: dict[str, tuple[str, dict[str, pl.DataFrame]] | None] = {}
        for name, window in windows.items():
            members = season_conferences(supplemental, window.season)
            if target not in members:
                peers[name] = None
                continue
            conference_id, conference = members[target]
            teams = {team: frame for team, frame in self._league_teams(request, window, supplemental).items()
                     if members.get(team, ("",))[0] == conference_id}
            peers[name] = (conference, teams)

        def ranking(window: str, metric: str) -> dict[str, Any] | None:
            if not peers.get(window):
                return None
            conference, teams = peers[window]
            values = {team: value for team, frame in teams.items() if (value := _metric(frame, metric, "team")) is not None}
            if target not in values or len(values) < 2:
                return None
            higher = METRICS[metric][5] is not False
            rank = 1 + sum(value > values[target] if higher else value < values[target] for value in values.values())
            return {"conference": conference, "rank": rank, "teams": len(values), "value": values[target],
                    "average": statistics.mean(values.values())}

        added = []
        for item in evidence:
            if not item.metric.endswith("_league_rank"):
                continue
            metric = item.metric.removesuffix("_league_rank")
            current, previous = ranking("comparison", metric), ranking("baseline", metric)
            if current is None:
                continue
            parameters = {"metric": metric, "season": request.scope.comparison.season, "conference": current["conference"],
                          "rank": current["rank"], "teams": current["teams"]}
            moved = previous is not None and previous["conference"] != current["conference"]
            added.append(item.model_copy(update={
                "evidence_id": stable_id("evidence", {**parameters, "kind": "conference_rank"}),
                "metric": f"{metric}_conference_rank",
                "label": f"Conference rank: {METRICS[metric][0]} ({current['conference']})",
                "value": current["rank"],
                "comparison_value": current["value"],
                "unit": f"rank of {current['teams']} in the {current['conference']}",
                "sample_size": current["teams"],
                "context": {
                    "conference": current["conference"], "rank": current["rank"], "teams": current["teams"],
                    "conference_average": round(current["average"], 6),
                    "distance_from_conference_average": round(current["value"] - current["average"], 6),
                    **({"baseline_conference": previous["conference"], "baseline_rank": previous["rank"],
                        "baseline_teams": previous["teams"], "baseline_conference_average": round(previous["average"], 6),
                        "changed_conference": moved} if previous else {}),
                },
            }))
        resume, resume_executions = self._resume_context(request, supplemental, manifest_ids, started_at)
        return evidence + added + resume, executions + resume_executions

    def _resume_context(self, request: AnalysisRequest, supplemental: dict[str, dict[int, pl.DataFrame]], manifest_ids: list[str],
                        started_at: datetime) -> tuple[list[AggregateEvidence], list[ToolExecutionRecord]]:
        """Résumé ratings and tournament runs (résumé domain) or roster continuity (roster domain), for team subjects."""
        if request.analysis_domain not in {"resume", "roster"} or (request.subject is not None and request.subject.type != "team"):
            return [], []
        target = identifier(request.subject.id if request.subject else request.scope.team)
        windows = {"baseline": request.scope.baseline, "comparison": request.scope.comparison}
        evidence: list[AggregateEvidence] = []
        executions: list[ToolExecutionRecord] = []

        def add(tool: str, metric: str, label: str, value: Any, baseline: Any, comparison: Any, unit: str, sample: int,
                context: dict[str, Any]) -> None:
            parameters = {"tool": tool, "metric": metric, "team": target, "baseline": windows["baseline"].model_dump(mode="json"),
                          "comparison": windows["comparison"].model_dump(mode="json")}
            execution_id = stable_id("execution", parameters)
            evidence.append(AggregateEvidence(
                evidence_id=stable_id("evidence", parameters), metric=metric, label=label, value=value,
                baseline_value=baseline, comparison_value=comparison, unit=unit, sample_size=sample,
                row_set_sha256=stable_id("rows", {**parameters, "context": context}), dataset_manifest_ids=manifest_ids,
                tool_execution_id=execution_id, context=context))
            if not any(item.execution_id == execution_id for item in executions):
                executions.append(ToolExecutionRecord(execution_id=execution_id, tool=tool, parameters=parameters, started_at=started_at,
                                                      duration_ms=0, result_sha256=stable_id("rows", parameters),
                                                      dataset_manifest_ids=manifest_ids))

        if request.analysis_domain == "resume":
            rows: dict[str, dict[str, Any] | None] = {}
            for name, window in windows.items():
                schedule = supplemental.get("schedules", {}).get(window.season, pl.DataFrame())
                games = segment_game_ids(schedule, window.season, _effective_segment(_window_segment(window), request.scope.season_type))
                as_of = window_end(schedule, games, target)
                try:
                    resume = season_resume_as_of(schedule, supplemental.get("team_boxscores", {}).get(window.season, pl.DataFrame()),
                                                 as_of, self.rules.league)
                except Exception:  # noqa: BLE001 - the résumé is extra context; its absence is reported, not fatal
                    logger.exception("college_resume_failed season=%s", window.season)
                    resume = pl.DataFrame()
                rows[name] = resume_row(resume, target)
                if rows[name] is not None:
                    rows[name]["as_of"] = (as_of - timedelta(days=1)).isoformat() if as_of else None
            before, after = rows["baseline"], rows["comparison"]
            if after is not None:
                for metric, (label, unit, higher) in RESUME_METRICS.items():
                    current = after.get(metric)
                    if current is None:
                        continue
                    previous = before.get(metric) if before else None
                    add("season_resume", metric, label, round(current, 4), round(previous, 4) if previous is not None else None,
                        round(current, 4), unit, int(after.get("games") or 0),
                        {"higher_is_better": higher, "teams": after["teams"], "as_of": after.get("as_of"),
                         **({"baseline_as_of": before.get("as_of")} if before else {}),
                         "record": f"{after.get('wins')}-{after.get('losses')}",
                         "quads": {f"quad{n}": f"{after.get(f'quad{n}_w')}-{after.get(f'quad{n}_l')}" for n in range(1, 5)},
                         **({"baseline_record": f"{before.get('wins')}-{before.get('losses')}",
                             "baseline_quads": {f"quad{n}": f"{before.get(f'quad{n}_w')}-{before.get(f'quad{n}_l')}" for n in range(1, 5)}}
                            if before else {}),
                         "method": "SportsDataverse season_resume: opponent-adjusted ratings from every played game; NET-style "
                                   "score 0.8 z(adjusted margin) + 0.2 z(wins above bubble); quads by opponent rank and venue."})
            for name, window in windows.items():
                if name == "baseline" and window.season == windows["comparison"].season:
                    continue
                for run in tournament_runs(supplemental.get("schedules", {}).get(window.season, pl.DataFrame()), target):
                    kind = TOURNAMENT_KINDS.get(run["kind"], "Tournament")
                    add("tournament_runs", f"tournament_run_{run['kind']}_{window.season}", f"{kind} {window.season}: {run['name']}",
                        f"{run['last_round']} · {run['result']} · {run['wins']}-{run['losses']}", None, run["wins"],
                        "wins in the tournament", run["games"], {**run, "season": window.season})
        else:
            for name, window in windows.items():
                if name == "baseline" and window.season == windows["comparison"].season:
                    continue
                current = supplemental.get("player_boxscores", {}).get(window.season, pl.DataFrame())
                previous = supplemental.get("previous_player_boxscores", {}).get(window.season)
                if previous is None:
                    previous = supplemental.get("player_boxscores", {}).get(window.season - 1, pl.DataFrame())
                continuity = roster_continuity(current, previous, target)
                if continuity is None:
                    continue
                for metric, label in (("returning_minutes_pct", "Minutes from returning players"),
                                      ("transfer_minutes_pct", "Minutes from transfers in"),
                                      ("new_minutes_pct", "Minutes from players new to Division I box scores"),
                                      ("departed_minutes_pct", "Last season's minutes that left")):
                    if continuity[metric] is None:
                        continue
                    add("roster_continuity", f"{metric}_{window.season}", f"{label} ({window.season - 1}–{str(window.season)[-2:]})",
                        round(continuity[metric], 4), None, round(continuity[metric], 4), "share of team minutes",
                        continuity["players"], {**continuity, "season": window.season, "previous_season": window.season - 1})
        return evidence, executions

    def _lineup_windows(
            self,
            request: AnalysisRequest,
            datasets: dict[int, pl.DataFrame],
            supplemental: dict[str, dict[int, pl.DataFrame]],
            windows: list[tuple[int, str]],
            source: str | None = None,
    ) -> tuple[list[pl.DataFrame], dict[str, Any]]:
        """Five-player units for each window, summed from the NCAA lineup stints of the window's games."""
        del datasets, source
        subject = request.subject
        frames: list[pl.DataFrame] = []
        coverage = {"games": 0, "minutes": 0.0, "resolved_minutes": 0.0}
        for season, segment in windows:
            stints = supplemental.get("lineups", {}).get(season, pl.DataFrame())
            if stints.is_empty() or "group_id" not in stints.columns:
                raise ValueError(f"lineup metrics need NCAA lineup stints for {season} ({LINEUP_FIRST_SEASON} onward); none are synced")
            schedule = supplemental.get("schedules", {}).get(season, pl.DataFrame())
            games = segment_game_ids(schedule, season, _effective_segment(segment, request.scope.season_type))
            scoped = stints.filter(pl.col("game_id").is_in(sorted(games)))
            team = identifier(subject.id if subject.type == "team" else subject.team_id)
            if team:
                scoped = scoped.filter(pl.col("team_id") == team)
            if subject.type == "player":
                player = identifier(subject.id)
                scoped = scoped.filter(pl.any_horizontal([pl.col(f"athlete_id_{index}") == player for index in range(1, 6)]))
            units = lineup_units(scoped)
            if units.is_empty():
                raise ValueError(f"no NCAA lineup stint in {season} matches this subject and segment")
            coverage["games"] += scoped["game_id"].n_unique()
            coverage["minutes"] += float(scoped["minutes"].sum() or 0)
            coverage["resolved_minutes"] += float(scoped.filter(pl.col("group_id").is_not_null())["minutes"].sum() or 0)
            frames.append(units)
        share = round(coverage["resolved_minutes"] / coverage["minutes"], 4) if coverage["minutes"] else 0.0
        return frames, {"source": "ncaa_lineup_stints", "coverage": coverage, "resolved_share": share}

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
