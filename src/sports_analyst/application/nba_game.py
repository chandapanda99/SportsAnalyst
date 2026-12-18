"""Read-only NBA game browsing over locally synced, game-filtered snapshots."""
from __future__ import annotations

import math
from typing import Any

import polars as pl

from sports_analyst.analysis.ordering import unique_records
from sports_analyst.models import DatasetManifest, PlayEvidence

MAX_GAME_EVENTS = 1500
GAME_STATE_FIELDS = ("home_team_fouls", "away_team_fouls", "home_bonus", "away_bonus", "player_fouls", "player_fouled_out",
                     "home_team_code", "away_team_code")
TOP_PLAYERS_PER_TEAM = 5
# Small per-game context packages; each is filtered to the cited game before use.
CONTEXT_DATASETS = ("lineups_v3", "possessions_v3", "game_rosters", "stats_game_rosters")
TEAM_FIELDS = {
    "points": ("team_score",),
    "field_goals_made": ("field_goals_made",),
    "field_goals_attempted": ("field_goals_attempted",),
    "three_point_field_goals_made": ("three_point_field_goals_made",),
    "three_point_field_goals_attempted": ("three_point_field_goals_attempted",),
    "free_throws_made": ("free_throws_made",),
    "free_throws_attempted": ("free_throws_attempted",),
    "offensive_rebounds": ("offensive_rebounds",),
    "defensive_rebounds": ("defensive_rebounds",),
    "rebounds": ("total_rebounds", "rebounds"),
    "assists": ("assists",),
    "steals": ("steals",),
    "blocks": ("blocks",),
    "turnovers": ("total_turnovers", "turnovers"),
    "fouls": ("fouls", "personal_fouls"),
}
PLAYER_FIELDS = {
    "minutes": ("minutes",),
    "points": ("points",),
    "rebounds": ("rebounds", "total_rebounds"),
    "assists": ("assists",),
    "steals": ("steals",),
    "blocks": ("blocks",),
    "turnovers": ("turnovers",),
    "plus_minus": ("plus_minus",),
}


def game_plays(application, investigation_id: str, evidence_id: str) -> dict[str, Any]:
    bundle = application.store.get_investigation(investigation_id)
    cited = next((item for item in bundle.play_evidence if item.evidence_id == evidence_id), None)
    if cited is None:
        raise KeyError("Selected play evidence was not found")
    from sports_analyst.plugins.basketball import BASKETBALL_SPORTS

    if cited.sport not in BASKETBALL_SPORTS:
        raise ValueError("Basketball play evidence is required")
    connector, plugin = application._sport(cited.sport)
    warnings: list[str] = []
    box_score = _box_score(application, connector, bundle, cited, warnings)
    frame, manifest = _game_frame(application, connector, bundle, cited, "play_by_play", warnings)
    if (frame is None or manifest is None) and hasattr(connector, "game_play_by_play"):
        # College seasons are ~100 MB; one game comes straight from ESPN instead.
        try:
            fetched = connector.game_play_by_play(str(cited.game_id), cited.season)
        except Exception:  # noqa: BLE001 - any network or parse failure falls back to the saved cited event
            fetched = None
        if fetched is not None:
            frame, manifest = fetched
            warnings.append("This game's events were fetched from ESPN on their own; the season's play-by-play is not downloaded")
    if frame is None or manifest is None or "play_id" not in frame.columns:
        return fallback(cited, box_score)
    if cited.sport != "nba":
        from sports_analyst.plugins.college_basketball import id_coded

        frame = id_coded(frame)
    try:
        frame = unique_records(frame.drop_nulls(["game_id", "play_id"]), ["game_id", "play_id"], "NBA game event")
        frame = frame.with_columns(pl.col("play_id").cast(pl.Float64, strict=False).alias("_order")).sort("_order").drop("_order")
        if frame.is_empty():
            return fallback(cited, box_score)
        if frame.height > MAX_GAME_EVENTS:
            raise ValueError("The saved game exceeds the supported event-browser bound")
        context: dict[str, dict[int, pl.DataFrame]] = {}
        for dataset in CONTEXT_DATASETS:
            loaded, _ = _game_frame(application, connector, bundle, cited, dataset, warnings, required=False)
            if loaded is not None:
                context[dataset] = {cited.season: loaded}
        crosswalk = _season_frame(application, connector, cited, "player_crosswalk")
        if crosswalk is not None:
            context["player_crosswalk"] = {cited.season: crosswalk}
        plays = plugin.game_events(frame, manifest, context)
    except (OSError, RuntimeError, ValueError):
        return fallback(cited, box_score)
    # Preserve the exact cited snapshot and selection metadata; browsing never rewrites the report.
    plays = [_keep_cited(cited, play) if play.play_id == cited.play_id else play for play in plays]
    if not any(play.play_id == cited.play_id for play in plays):
        plays.append(cited)
        plays.sort(key=lambda play: play.play_id)
        warnings.append("The saved cited event was not present in the current snapshot and has been preserved")
    saved = next((item for item in bundle.dataset_manifests if item.manifest_id == cited.dataset_manifest_id), None)
    if saved and saved.sha256 != manifest.sha256:
        warnings.append("Other events use the current synced snapshot, which differs from this saved analysis")
    return {"plays": plays, "box_score": box_score,
            "coverage": f"{frame.height} recorded game events in the synced snapshot; completeness is not assumed",
            "message": "; ".join(warnings) or "Game context includes both teams and events outside the analysis. "
                       "Only the original cited event is report evidence."}


def _keep_cited(cited: PlayEvidence, browsed: PlayEvidence) -> PlayEvidence:
    """The saved cited event, plus game-state fields (team fouls, bonus) that older saved reports did not record."""
    if cited.visualization is None or browsed.visualization is None:
        return cited
    state = {name: getattr(browsed.visualization, name) for name in GAME_STATE_FIELDS
             if getattr(cited.visualization, name) is None and getattr(browsed.visualization, name) is not None}
    return cited.model_copy(update={"visualization": cited.visualization.model_copy(update=state)}) if state else cited


def fallback(cited: PlayEvidence, box_score: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"plays": [cited], "box_score": box_score,
            "coverage": "Saved cited event only; game play-by-play is unavailable",
            "message": f"Sync this {'NBA' if cited.sport == 'nba' else 'college'} season's play-by-play and retry to browse the game. "
                       "The saved analysis is preserved.",
            "retryable": True}


def _candidates(application, bundle, cited: PlayEvidence, dataset: str) -> list[DatasetManifest]:
    """Current snapshots first (league-wide before team-scoped), then the snapshot saved with the analysis."""
    current = sorted((item for item in application.store.manifests(dataset, cited.sport) if item.season == cited.season and item.row_count),
                     key=lambda item: item.partition_key is not None)
    saved = [item for item in bundle.dataset_manifests
             if item.dataset == dataset and item.season == cited.season and item.sport == cited.sport]
    if dataset == "play_by_play":
        saved.sort(key=lambda item: item.manifest_id != cited.dataset_manifest_id)
    ordered: dict[str, DatasetManifest] = {}
    for item in [*current, *saved]:
        ordered.setdefault(item.manifest_id, item)
    return list(ordered.values())


def _game_frame(application, connector, bundle, cited: PlayEvidence, dataset: str, warnings: list[str],
                required: bool = True) -> tuple[pl.DataFrame | None, DatasetManifest | None]:
    """The cited game's rows from the first snapshot that records them."""
    failed = False
    for manifest in _candidates(application, bundle, cited, dataset):
        if "game_id" not in manifest.columns:
            continue
        try:
            frame = application._load_dataset(connector, manifest, predicate=pl.col("game_id").cast(pl.String) == str(cited.game_id))
        except (OSError, RuntimeError, ValueError):
            failed = True
            continue
        if not frame.is_empty():
            return _finite(frame), manifest
    if failed and not required:
        warnings.append(f"{dataset} context could not load")
    return None, None


def _season_frame(application, connector, cited: PlayEvidence, dataset: str) -> pl.DataFrame | None:
    manifest = next((item for item in application.store.manifests(dataset, cited.sport) if item.season in {0, cited.season}), None)
    if manifest is None:
        return None
    try:
        return application._load_dataset(connector, manifest)
    except (OSError, RuntimeError, ValueError):
        return None


def _finite(frame: pl.DataFrame) -> pl.DataFrame:
    floats = [name for name, dtype in frame.schema.items() if dtype in {pl.Float32, pl.Float64}]
    if not floats:
        return frame
    return frame.with_columns([pl.when(pl.col(name).is_finite()).then(pl.col(name)).otherwise(None).alias(name) for name in floats])


def _number(row: dict[str, Any], names: tuple[str, ...]) -> float | None:
    for name in names:
        value = row.get(name)
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            return int(number) if number.is_integer() else round(number, 1)
    return None


def _text(row: dict[str, Any], names: tuple[str, ...]) -> str | None:
    return next((str(row[name]) for name in names if row.get(name) not in {None, ""}), None)


def _box_score(application, connector, bundle, cited: PlayEvidence, warnings: list[str]) -> dict[str, Any] | None:
    """Both teams' recorded box-score lines and each team's leading scorers; missing statistics stay missing."""
    from sports_analyst.plugins.nba import canonical_nba_team

    def team_code(row: dict[str, Any]) -> str | None:
        if cited.sport != "nba":  # College teams are keyed by ESPN team id, as in the analysis.
            return _text(row, ("team_id",))
        return canonical_nba_team(row.get("team_abbreviation"))

    teams_frame, team_manifest = _game_frame(application, connector, bundle, cited, "team_boxscores", warnings, required=False)
    players_frame, player_manifest = _game_frame(application, connector, bundle, cited, "player_boxscores", warnings, required=False)
    if teams_frame is None and players_frame is None:
        return None
    teams: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in (teams_frame.iter_rows(named=True) if teams_frame is not None else []):
        code = team_code(row) or _text(row, ("team_abbreviation",))
        if not code or code in seen:
            continue
        seen.add(code)
        teams.append({"team": code, "name": _text(row, ("team_display_name", "team_name", "team_short_display_name")),
                      "home_away": _text(row, ("team_home_away", "home_away")),
                      **{field: _number(row, names) for field, names in TEAM_FIELDS.items()}})
    players: list[dict[str, Any]] = []
    if players_frame is not None:
        rows = []
        for row in players_frame.iter_rows(named=True):
            if str(row.get("did_not_play")).lower() == "true":
                continue
            points = _number(row, ("points",))
            minutes = _number(row, ("minutes",))
            if points is None and not minutes:
                continue
            rows.append(row)
        by_team: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            code = team_code(row) or _text(row, ("team_abbreviation",)) or ""
            by_team.setdefault(code, []).append(row)
        for code, team_rows in sorted(by_team.items()):
            team_rows.sort(key=lambda row: (-(_number(row, ("points",)) or 0), -(_number(row, ("minutes",)) or 0)))
            for row in team_rows[:TOP_PLAYERS_PER_TEAM]:
                players.append({
                    "team": code,
                    "player_id": _text(row, ("player_id", "athlete_id")),
                    "name": _text(row, ("player_name", "athlete_display_name", "display_name")) or "Recorded player",
                    "position": _text(row, ("athlete_position_abbreviation", "position")),
                    "starter": row.get("starter") if isinstance(row.get("starter"), bool) else None,
                    **{field: _number(row, names) for field, names in PLAYER_FIELDS.items()},
                })
    context = _college_context(application, connector, bundle, cited, warnings) if cited.sport != "nba" else None
    return {"teams": teams, "players": players, **({"context": context} if context else {}),
            "source_packages": [name for name, manifest in (("team_boxscores", team_manifest), ("player_boxscores", player_manifest),
                                                            ("schedules", context))
                                if manifest is not None],
            "note": "Recorded box-score lines for this game; leaders are the top scorers per team. Missing statistics stay blank."}


def _college_context(application, connector, bundle, cited: PlayEvidence, warnings: list[str]) -> dict[str, Any] | None:
    """The college game's setting from the ESPN schedule: venue, neutral site, conference game, event and AP ranks."""
    frame, _ = _game_frame(application, connector, bundle, cited, "schedules", warnings, required=False)
    if frame is None or frame.is_empty():
        return None
    row = frame.row(0, named=True)

    def rank(side: str) -> int | None:
        value = _number(row, (f"{side}_current_rank",))
        return int(value) if value is not None and 1 <= value <= 25 else None  # ESPN uses 99 for unranked

    def flag(name: str) -> bool | None:
        value = row.get(name)
        return value if isinstance(value, bool) else None

    context = {
        "venue": _text(row, ("venue_full_name",)),
        "city": ", ".join(part for part in (_text(row, ("venue_address_city",)), _text(row, ("venue_address_state",))) if part) or None,
        "neutral_site": flag("neutral_site"),
        "conference_game": flag("conference_competition"),
        "event": _text(row, ("notes_headline",)),
        "home_rank": rank("home"),
        "away_rank": rank("away"),
        "attendance": int(value) if (value := _number(row, ("attendance",))) else None,
    }
    return context if any(value is not None for value in context.values()) else None
