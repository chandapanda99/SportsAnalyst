"""Prepare and load scoped analysis inputs independently of report construction."""
from __future__ import annotations

import logging

import polars as pl

from sports_analyst.application.preparation import prepare_investigation
from sports_analyst.datasets.tiers import tiers
from sports_analyst.models import DatasetManifest
from sports_analyst.plugins.basketball import COLLEGE_BASKETBALL_SPORTS

logger = logging.getLogger("sports_analyst.service")


def primary_manifest(app, request, season, partition):
    """The season's play-by-play, or its schedule where college play-by-play is not published (2004-05).

    League-tier packages (soccer fixtures) are read for the whole league even when detail is partitioned by team.
    """
    if tiers(request.sport).is_league("play_by_play"):
        partition = None
    if request.sport == "cfb":
        return app.store.manifest_for_season(season, "schedules", request.sport, request.scope.competition, partition)
    if request.sport in COLLEGE_BASKETBALL_SPORTS:
        try:
            manifest = app.store.manifest_for_season(season, "play_by_play", request.sport, request.scope.competition, partition)
            if manifest.row_count and manifest.availability != "source_unavailable":
                return manifest
        except KeyError:
            pass
        return app.store.manifest_for_season(season, "schedules", request.sport, request.scope.competition, partition)
    return app.store.manifest_for_season(season, "play_by_play", request.sport, request.scope.competition, partition)


def load_investigation_data(app, request, identifier, connector, plugin):
    if request.sport == "soccer":
        from sports_analyst.datasets.soccer.expected_goals import PLAYER_XG_FIELDS
        from sports_analyst.plugins.soccer import DEFAULTS as SOCCER_DEFAULT_METRICS
        from sports_analyst.plugins.soccer import SEASON_METRICS

    partition, prepared_seasons = prepare_investigation(app, request, identifier)
    college = request.sport in COLLEGE_BASKETBALL_SPORTS
    manifests = {
        season: primary_manifest(app, request, season, partition)
        for season in prepared_seasons
    }
    pbp_columns = plugin.required_play_by_play_columns(request)
    if college:
        # Only the columns this season's play-by-play recorded; a season without play-by-play analyzes box scores alone.
        datasets = {season: (app._load_dataset(connector, manifest, [c for c in pbp_columns if c in manifest.columns])
                             if manifest.dataset == "play_by_play" else pl.DataFrame())
                    for season, manifest in manifests.items()}
    else:
        datasets = {
            season: app._load_dataset(
                connector,
                manifest,
                pbp_columns,
                app._nfl_play_by_play_predicate(request, manifest) if request.sport == "nfl" else None,
            )
            for season, manifest in manifests.items()
        }
    required_supplemental = plugin.required_supplemental_datasets(request)
    analysis_seasons = set(request.scope.included_seasons)
    supplemental_manifests: dict[str, dict[int, DatasetManifest]] = {}
    candidates = app.store.manifests(sport=request.sport, competition=request.scope.competition,
        **({"provider_id": None, "processing_version": None} if request.sport == "soccer" else {}))
    scoped_packages = {(item.dataset, item.season) for item in candidates if item.partition_key == partition}
    for manifest in candidates:
        if manifest.row_count == 0:
            continue
        if request.sport in {"cfb", "soccer"} and manifest.partition_key != partition:
            continue
        if request.sport in {"nfl", "nba", *COLLEGE_BASKETBALL_SPORTS}:
            if manifest.partition_key not in {None, partition}:
                continue
            if partition and manifest.partition_key is None and (manifest.dataset, manifest.season) in scoped_packages:
                continue
        if manifest.dataset in {"play_by_play", "teams"}:
            continue
        if manifest.dataset not in required_supplemental:
            continue
        if manifest.dataset != "players" and manifest.season not in analysis_seasons:
            continue
        supplemental_manifests.setdefault(manifest.dataset, {})[manifest.season] = manifest
    supplemental = {
        dataset: {season: app._load_dataset(connector, manifest) for season, manifest in season_manifests.items()}
        for dataset, season_manifests in supplemental_manifests.items()
    }
    if request.sport in COLLEGE_BASKETBALL_SPORTS and request.analysis_domain == "roster":
        load_previous_player_boxscores(app, request, connector, supplemental_manifests, supplemental)
    if request.sport == "cfb" and request.subject and request.subject.type == "team":
        load_cfb_opponent_games(app, request, identifier, connector, datasets, supplemental)
        load_cfb_league_games(app, request, connector, supplemental_manifests, supplemental)
        if getattr(app.settings, "cfb_cfbd_enabled", False):
            load_cfbd_league_tables(app, request, identifier, connector, supplemental)
    if request.sport == "soccer" and request.subject and request.subject.type == "player" and "assists" in request.metrics:
        for season in sorted(analysis_seasons):
            try:
                dataset_name = f"player_game_logs_{request.subject.id}"
                try:
                    manifest = app.store.manifest_for_season(season, dataset_name, "soccer", request.scope.competition)
                except KeyError:
                    manifest = connector.player_game_log_manifest(request.scope.competition, season, request.subject.id)
                    app.store.save_manifest(manifest)
                supplemental_manifests.setdefault("player_game_logs", {})[season] = manifest
                supplemental.setdefault("player_game_logs", {})[season] = app._load_dataset(connector, manifest)
            except (OSError, ValueError) as error:
                logger.warning("soccer_player_gamelog_unavailable competition=%s season=%s player=%s error=%s",
                               request.scope.competition, season, request.subject.id, error)
    if (request.sport == "soccer" and request.subject and request.subject.type == "player"
            and set(request.metrics or SOCCER_DEFAULT_METRICS.get(request.analysis_domain, [])) & set(PLAYER_XG_FIELDS)):
        def player_xg_progress() -> None:
            app.events.emit(identifier, "loading", "Loading recorded player expected goals", 0.2)

        player_xg_progress()
        for season in sorted(analysis_seasons):
            try:
                manifest = connector.player_expected_goals_manifest(
                    request.scope.competition, season, request.subject.id,
                    datasets[season], supplemental.get("lineups", {}).get(season, pl.DataFrame()), player_xg_progress,
                )
                app.store.save_manifest(manifest)
                supplemental_manifests.setdefault("player_expected_goals", {})[season] = manifest
                supplemental.setdefault("player_expected_goals", {})[season] = app._load_dataset(connector, manifest)
            except (OSError, ValueError) as error:
                logger.warning("soccer_player_xg_unavailable competition=%s season=%s player=%s error=%s",
                               request.scope.competition, season, request.subject.id, error)
    if request.sport == "soccer" and request.subject and set(request.metrics) & set(SEASON_METRICS):
        if request.scope.comparison_design != "full_seasons" or any(
                window.start_date or window.end_date for window in (request.scope.baseline, request.scope.comparison)):
            raise ValueError("Published season statistics require full-season comparisons without date filters")
        def season_stats_progress() -> None:
            app.events.emit(identifier, "loading", "Loading published soccer season statistics", 0.2)
        for season in sorted(analysis_seasons):
            season_stats_progress()
            try:
                manifest = connector.season_statistics_manifest(request.scope.competition, season,
                    request.subject.type, str(request.subject.id), datasets[season],
                    supplemental.get("lineups", {}).get(season, pl.DataFrame()), season_stats_progress)
                app.store.save_manifest(manifest)
                supplemental_manifests.setdefault("season_statistics", {})[season] = manifest
                supplemental.setdefault("season_statistics", {})[season] = app._load_dataset(connector, manifest)
            except (OSError, ValueError) as error:
                logger.warning("soccer_season_statistics_unavailable season=%s error=%s", season, error)
    return partition, manifests, datasets, supplemental_manifests, supplemental


def load_previous_player_boxscores(app, request, connector, supplemental_manifests, supplemental):
    """Roster continuity compares each season's players with the season before; its player box scores are league-tier
    files (a few MB), so a missing one is downloaded here. Kept apart from the analysis seasons' own box scores."""
    for season in sorted(set(request.scope.included_seasons)):
        previous = season - 1
        if previous in supplemental.get("player_boxscores", {}):
            continue
        try:
            try:
                manifest = app.store.manifest_for_season(previous, "player_boxscores", request.sport)
            except KeyError:
                manifest = connector.sync([previous], ["player_boxscores"])[0]
                app.store.save_manifest(manifest)
            supplemental_manifests.setdefault("previous_player_boxscores", {})[season] = manifest
            supplemental.setdefault("previous_player_boxscores", {})[season] = app._load_dataset(connector, manifest)
        except Exception as error:  # noqa: BLE001 - continuity is reported as unavailable instead
            logger.warning("previous_player_boxscores_unavailable sport=%s season=%s error=%s", request.sport, previous, error)


def load_cfb_opponent_games(app, request, identifier, connector, datasets, supplemental):
    """Each opponent's other games in the comparison seasons, for schedule-adjusted context.

    Points come from the opponents' ESPN team schedules (cached requests, no box-score downloads); yardage is added
    only for opponents whose own team package is already installed. Failures leave the context out, never the report.
    """
    from sports_analyst.plugins.cfb_opponents import collect_opponent_games

    team = str(request.subject.id)

    def installed_stats(opponent, season):
        manifests = [item for item in app.store.manifests("team_stats", "cfb", partition_key=f"team:{opponent}")
                     if item.season == season and item.row_count]
        return app._load_dataset(connector, manifests[-1]) if manifests else None

    def progress(message):
        app.events.emit(identifier, "loading", message, 0.2)

    for season in sorted({request.scope.baseline.season, request.scope.comparison.season}):
        if season not in datasets:
            continue
        try:
            supplemental.setdefault("opponent_games", {})[season] = collect_opponent_games(
                datasets[season], team, season, getattr(connector, "schedule"), installed_stats, progress)
        except Exception as error:  # Context only: the report never depends on it.
            logger.warning("cfb_opponent_context_unavailable season=%s error=%s", season, error)


def load_cfb_league_games(app, request, connector, supplemental_manifests, supplemental):
    """Per-team game rows from the national league-tier files, for FBS and conference ranks. Context only."""
    from sports_analyst.plugins.cfb_league_box import team_game_table

    installed = [item for item in app.store.manifests(sport="cfb") if item.partition_key is None and item.row_count
                 and item.availability == "available" and item.dataset in {"league_schedules", "league_team_boxscores"}]
    for season in sorted({request.scope.baseline.season, request.scope.comparison.season}):
        latest = {}
        for item in installed:  # Newest first.
            if item.season == season:
                latest.setdefault(item.dataset, item)
        if len(latest) < 2:
            continue
        try:
            supplemental.setdefault("cfb_league_games", {})[season] = team_game_table(
                app._load_dataset(connector, latest["league_schedules"]), app._load_dataset(connector, latest["league_team_boxscores"]))
            for dataset, manifest in latest.items():
                supplemental_manifests.setdefault(dataset, {})[season] = manifest
        except Exception as error:  # Context only: the report never depends on it.
            logger.warning("cfb_league_games_unavailable season=%s error_type=%s detail=%s",
                           season, type(error).__name__, str(error)[:300])


def load_cfbd_league_tables(app, request, identifier, connector, supplemental):
    """Per-team game totals from the CFBD-derived season file, for national and conference context.

    Runs only with CFB_CFBD_ENABLED (which itself requires CFB_SECONDARY_USAGE_CONFIRMED). The season file is
    downloaded once, checksum-verified and cached; its per-team reduction is cached beside it.
    """
    from sports_analyst.datasets.cfb_secondary import SecondarySources
    from sports_analyst.plugins.cfb_league import team_game_table

    adapter = SecondarySources(connector.source, app.settings)
    for season in sorted({request.scope.baseline.season, request.scope.comparison.season}):
        app.events.emit(identifier, "loading", f"Loading national college-football play data · {season}", 0.2)
        try:
            path, asset = adapter.cfbd_season_asset(season)
            table = team_game_table(path).with_columns(source_asset_sha256=pl.lit(str(asset.get("digest") or "")))
            supplemental.setdefault("cfbd_team_games", {})[season] = table
        except Exception as error:  # Context only: the report never depends on it.
            logger.warning("cfbd_league_context_unavailable season=%s error_type=%s detail=%s",
                           season, type(error).__name__, str(error)[:300])
