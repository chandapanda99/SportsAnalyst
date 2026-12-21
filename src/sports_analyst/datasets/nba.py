from __future__ import annotations

import importlib.metadata
import importlib.util
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import monotonic, perf_counter
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import polars as pl

from sports_analyst.config import Settings, get_settings
from sports_analyst.datasets.availability import missing_source, unavailable_snapshot
from sports_analyst.datasets.optional import load_optional_module
from sports_analyst.datasets.snapshots import SnapshotReader, sha256_file
from sports_analyst.models import DatasetManifest, stable_id

logger = logging.getLogger(__name__)

NBA_ATTRIBUTION = "Data loaded through SportsDataverse from its published NBA data releases."
NBA_LICENSE = "See the source release metadata for the selected dataset."


def normalize_season_phase(frame):
    """Recorded native/ESPN season types share one explicit, lossless phase mapping."""
    columns = set(frame.collect_schema().names()) if isinstance(frame, pl.LazyFrame) else set(frame.columns)
    source = "season_type" if "season_type" in columns else "season_type_id" if "season_type_id" in columns else None
    if source is None:
        return frame
    raw = pl.col(source).cast(pl.String)
    label = raw.str.to_lowercase().str.replace_all(r"[ _]", "-")
    expressions = [label.replace_strict({"1": 1, "2": 2, "3": 3, "preseason": 1,
        "regular-season": 2, "playoffs": 3, "play-in": 3}, default=None, return_dtype=pl.Int32).alias("season_type")]
    if "source_season_type" not in columns:
        expressions.append(raw.alias("source_season_type"))
    if "notes_headline" not in columns:
        expressions.append(pl.when(label == "play-in").then(pl.lit("Play-In")).otherwise(pl.lit("")).alias("notes_headline"))
    return frame.with_columns(expressions)


class NBADatasetDefinition(NamedTuple):
    loader: str
    minimum: int
    release: str
    available_seasons: tuple[int, ...]


def _seasons(first: int, last: int) -> tuple[int, ...]:
    return tuple(range(first, last + 1))


def latest_game_season(today: date | None = None) -> int:
    """END year of the newest season with published game files.

    SportsDataverse starts a season's game, box-score and stats files when it tips off in October.
    """
    today = today or datetime.now(UTC).date()
    return today.year + int(today.month >= 10)


def latest_listing_season(today: date | None = None) -> int:
    """END year of the newest season with schedules, rosters, draft and crosswalk files (from July)."""
    today = today or datetime.now(UTC).date()
    return today.year + int(today.month >= 7)


GAME_SEASON = latest_game_season()
LISTING_SEASON = latest_listing_season()

# Release tags reviewed against the published sportsdataverse-data assets on 2026-12-14; every tag
# below publishes files through the 2026-27 season. The last season follows the calendar, so a new
# season appears without editing this table.
# Only high-level release loaders belong in the sync UI; live endpoint wrappers
# and predictive/model helpers remain behind analysis tools.
NBA_DATASETS: dict[str, NBADatasetDefinition] = {
    "play_by_play": NBADatasetDefinition("load_nba_pbp", 2002, "espn_nba_pbp", _seasons(2002, GAME_SEASON)),
    "schedules": NBADatasetDefinition("load_nba_schedule", 2002, "espn_nba_schedules", _seasons(2002, LISTING_SEASON)),
    "team_boxscores": NBADatasetDefinition("load_nba_team_boxscore", 2002, "espn_nba_team_boxscores", _seasons(2002, GAME_SEASON)),
    "player_boxscores": NBADatasetDefinition("load_nba_player_boxscore", 2002, "espn_nba_player_boxscores", _seasons(2002, GAME_SEASON)),
    "shots": NBADatasetDefinition("load_nba_shots", 2002, "espn_nba_shots", _seasons(2002, GAME_SEASON)),
    "game_rosters": NBADatasetDefinition("load_nba_game_rosters", 2002, "espn_nba_game_rosters", _seasons(2002, GAME_SEASON)),
    "rosters": NBADatasetDefinition("load_nba_rosters", 2025, "espn_nba_rosters", _seasons(2025, LISTING_SEASON)),
    "officials": NBADatasetDefinition("load_nba_officials", 2002, "espn_nba_officials", _seasons(2002, GAME_SEASON)),
    "standings": NBADatasetDefinition("load_nba_standings", 2002, "espn_nba_standings", _seasons(2002, GAME_SEASON)),
    "player_season_stats": NBADatasetDefinition(
        "load_nba_player_season_stats", 2002, "espn_nba_player_season_stats", _seasons(2002, GAME_SEASON)
    ),
    "team_season_stats": NBADatasetDefinition("load_nba_team_season_stats", 2002, "espn_nba_team_season_stats", _seasons(2002, GAME_SEASON)),
    "draft": NBADatasetDefinition("load_nba_draft", 2003, "espn_nba_draft", _seasons(2003, LISTING_SEASON)),
    "stats_schedules": NBADatasetDefinition("load_nba_stats_schedules", 1996, "nba_stats_schedules", _seasons(1996, GAME_SEASON)),
    "stats_coaches": NBADatasetDefinition("load_nba_stats_coaches", 1997, "nba_stats_coaches", _seasons(1997, GAME_SEASON)),
    "stats_game_rosters": NBADatasetDefinition("load_nba_stats_game_rosters", 1997, "nba_stats_game_rosters", _seasons(1997, GAME_SEASON)),
    "lineups": NBADatasetDefinition("load_nba_stats_lineups", 2008, "nba_stats_lineups", _seasons(2008, GAME_SEASON)),
    "stats_officials": NBADatasetDefinition("load_nba_stats_officials", 1997, "nba_stats_officials", _seasons(1997, GAME_SEASON)),
    "stats_play_by_play": NBADatasetDefinition("load_nba_stats_pbp", 1996, "nba_stats_pbp", _seasons(1996, GAME_SEASON)),
    "stats_player_boxscores": NBADatasetDefinition(
        "load_nba_stats_player_boxscores", 1997, "nba_stats_player_boxscores", _seasons(1997, GAME_SEASON)
    ),
    "stats_player_game_logs": NBADatasetDefinition(
        "load_nba_stats_player_game_logs", 1997, "nba_stats_player_game_logs", _seasons(1997, GAME_SEASON)
    ),
    "stats_player_season_stats": NBADatasetDefinition(
        "load_nba_stats_player_season_stats", 1997, "nba_stats_player_season_stats", _seasons(1997, GAME_SEASON)
    ),
    "stats_rosters": NBADatasetDefinition("load_nba_stats_rosters", 1997, "nba_stats_rosters", _seasons(1997, GAME_SEASON)),
    "stats_shots": NBADatasetDefinition("load_nba_stats_shots", 1997, "nba_stats_shots", _seasons(1997, GAME_SEASON)),
    "stats_standings": NBADatasetDefinition("load_nba_stats_standings", 1997, "nba_stats_standings", _seasons(1997, GAME_SEASON)),
    "stats_team_boxscores": NBADatasetDefinition(
        "load_nba_stats_team_boxscores", 1997, "nba_stats_team_boxscores", _seasons(1997, GAME_SEASON)
    ),
    "stats_team_season_stats": NBADatasetDefinition(
        "load_nba_stats_team_season_stats", 1997, "nba_stats_team_season_stats", _seasons(1997, GAME_SEASON)
    ),
    "player_crosswalk": NBADatasetDefinition("load_nba_player_crosswalk", 2026, "nba_crosswalk", _seasons(2026, LISTING_SEASON)),
    "schedule_crosswalk": NBADatasetDefinition("load_nba_schedule_crosswalk", 2026, "nba_crosswalk", _seasons(2026, LISTING_SEASON)),
    "team_crosswalk": NBADatasetDefinition("load_nba_team_crosswalk", 2026, "nba_crosswalk", _seasons(2026, LISTING_SEASON)),
    "player_core": NBADatasetDefinition("load_nba_player_core", 2002, "espn_nba_player_core", _seasons(2002, GAME_SEASON)),
    "player_impact": NBADatasetDefinition("load_nba_player_impact", 1997, "nba_player_impact", _seasons(1997, GAME_SEASON)),
}

# Loadable for saved/local investigations, but deliberately not syncable: the
# SportsDataverse loaders exist while their bulk release tags do not.
NBA_LOCAL_ONLY_DATASETS: dict[str, NBADatasetDefinition] = {
    "lineups_v3": NBADatasetDefinition("load_nba_stats_lineups_v3", 2025, "nba_stats_lineups_v3", ()),
    "stats_play_by_play_v3": NBADatasetDefinition("load_nba_stats_pbp_v3", 2025, "nba_stats_pbpv3", ()),
    "possessions_v3": NBADatasetDefinition("load_nba_stats_possessions_v3", 2025, "nba_stats_possessions_v3", ()),
}
NBA_ALL_DATASETS = {**NBA_DATASETS, **NBA_LOCAL_ONLY_DATASETS}

# The date rules above only guess when a new season's files appear. Before a season is offered,
# one representative file per release family is checked on the source, so a season never shows
# up ahead of its files. Without an answer (offline, rate limited) the date rule stands.
RELEASE_BASE_URL = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
LISTING_DATASETS = frozenset({"schedules", "rosters", "draft", "player_crosswalk", "schedule_crosswalk", "team_crosswalk"})
PUBLICATION_PROBES = {  # family -> (release tag, file stem) of the file whose presence stands for the family
    "espn_games": ("espn_nba_pbp", "play_by_play"),
    "espn_listings": ("espn_nba_schedules", "nba_schedule"),
    "stats_games": ("nba_stats_pbp", "nba_play_by_play"),
    "crosswalks": ("nba_crosswalk", "nba_schedule_crosswalk"),
}
PROBE_RETRY_SECONDS = 3600
_publication_lock = Lock()
_published_through: dict[str, int] = {}
_next_probe: dict[str, float] = {}


def _release_family(dataset: str, definition: NBADatasetDefinition) -> str:
    if definition.release == "nba_crosswalk":
        return "crosswalks"
    if definition.release.startswith("espn_"):
        return "espn_listings" if dataset in LISTING_DATASETS else "espn_games"
    return "stats_games"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def release_asset_published(release: str, stem: str, season: int) -> bool | None:
    """True when the release has the season's parquet file, False when it does not, None when unknown."""
    request = Request(f"{RELEASE_BASE_URL}/{release}/{stem}_{season}.parquet", method="HEAD")
    try:
        with build_opener(_NoRedirect).open(request, timeout=3) as response:
            return 200 <= response.status < 400
    except HTTPError as error:  # the release answers with a redirect to the file, or 404 without one
        return True if 300 <= error.code < 400 else False if error.code == 404 else None
    except (OSError, ValueError):
        return None


def refresh_published_seasons(today: date | None = None, probe: Callable[[str, str, int], bool | None] | None = None,
                              force: bool = False) -> None:
    """Offer the newest season only once its files are published; checked at most hourly until they are."""
    probe = probe or release_asset_published
    candidate = latest_listing_season(today)  # the newest season that can have any file yet
    with _publication_lock:
        ends: dict[str, int] = {}
        # The checks are independent requests, so the ones still due run together.
        due = [family for family in PUBLICATION_PROBES
               if force or not (_published_through.get(family) == candidate or monotonic() < _next_probe.get(family, 0.0))]
        with ThreadPoolExecutor(max_workers=len(PUBLICATION_PROBES), thread_name_prefix="nba-probe") as executor:
            answers = dict(zip(due, executor.map(lambda family: probe(*PUBLICATION_PROBES[family], candidate), due), strict=True))
        for family in PUBLICATION_PROBES:
            fallback = latest_listing_season(today) if family in {"espn_listings", "crosswalks"} else latest_game_season(today)
            if family not in answers:  # already offered, or checked within the last hour
                ends[family] = _published_through.get(family, fallback)
                continue
            published = answers[family]
            if published is None:
                ends[family] = fallback
                _published_through.pop(family, None)
            else:
                ends[family] = candidate if published else candidate - 1
                _published_through[family] = ends[family]
            if ends[family] != candidate:
                _next_probe[family] = monotonic() + PROBE_RETRY_SECONDS
        for dataset, definition in NBA_DATASETS.items():
            first = definition.available_seasons[0]
            updated = definition._replace(available_seasons=_seasons(first, ends[_release_family(dataset, definition)]))
            NBA_DATASETS[dataset] = NBA_ALL_DATASETS[dataset] = updated

NBA_DEFAULT_DATASETS = ["play_by_play", "schedules", "team_boxscores", "player_boxscores"]

# SportsDataverse's NBA Stats loaders take a season's START year (2024 for 2024-25); ESPN loaders and
# this app label seasons by their END year. Manifests written with the translation carry this marker,
# so packages fetched before it (one season ahead of their label) are refetched and never analyzed.
NBA_STATS_START_YEAR_DATASETS = frozenset(name for name, item in NBA_ALL_DATASETS.items() if item.loader.startswith("load_nba_stats_"))
SEASON_LABEL_MARKER = "end_year_season_label"


def loader_season(dataset: str, season: int) -> int:
    return season - 1 if dataset in NBA_STATS_START_YEAR_DATASETS else season


def season_label_verified(manifest: DatasetManifest) -> bool:
    # Only NBA Stats packages are labelled by start year; college files share dataset names but not the convention.
    return (manifest.sport != "nba" or manifest.dataset not in NBA_STATS_START_YEAR_DATASETS
            or bool(manifest.coverage.get(SEASON_LABEL_MARKER)))


@lru_cache(maxsize=1)
def nba_live_transport_available() -> bool:
    """Return whether the optional NBA Stats transport is installed.

    Endpoint reachability is deliberately checked only when a live-backed tool
    is invoked; opening the app must never depend on a third-party service.
    """

    return importlib.util.find_spec("curl_cffi") is not None


class SportsDataverseNBAConnector:
    sport_id = "nba"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.settings.ensure_directories()
        self.data_dir = self.settings.data_dir / "raw" / self.sport_id
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._reader = SnapshotReader(self.settings, self.data_dir)

    @staticmethod
    def _loader_registry() -> dict[str, Callable[..., object]]:
        nba_loaders = load_optional_module("sportsdataverse.nba.nba_loaders", "NBA dataset sync")
        return {dataset: getattr(nba_loaders, definition[0]) for dataset, definition in NBA_DATASETS.items()}

    def sync(
        self,
        seasons: list[int],
        datasets: list[str] | None = None,
        progress_callback: Callable[[str, str, int, int, int], None] | None = None,
        manifest_callback: Callable[[DatasetManifest], None] | None = None,
        skip: set[tuple[str, int]] | None = None,
    ) -> list[DatasetManifest]:
        selected = list(dict.fromkeys(datasets or NBA_DEFAULT_DATASETS))
        unknown = sorted(set(selected) - set(NBA_DATASETS))
        if unknown:
            raise ValueError(f"unsupported SportsDataverse NBA datasets: {unknown}")
        work = [
            (season, dataset) for season in sorted(set(seasons)) for dataset in selected
        ]
        if not work:
            raise ValueError(
                "none of the selected NBA datasets are available for the selected seasons; choose a supported season or include a core dataset"
            )
        skipped = skip or set()
        manifests_by_index: dict[int, DatasetManifest] = {}
        pending: list[tuple[int, int, str]] = []
        completed = 0
        for index, (season, dataset) in enumerate(work):
            if (dataset, season) in skipped:
                completed += 1
                if progress_callback:
                    progress_callback("available", dataset, season, completed, len(work))
                continue
            pending.append((index, season, dataset))

        if not pending:
            return []
        loaders = self._loader_registry()
        from sportsdataverse.errors import SeasonNotFoundError

        def acquire(index: int, season: int, dataset: str) -> tuple[int, DatasetManifest | None]:
            item_started_at = perf_counter()
            if progress_callback:
                progress_callback("downloading", dataset, season, index, len(work))
            if season not in NBA_DATASETS[dataset].available_seasons:
                path = self.data_dir / f"{dataset}_{season}.parquet"
                return index, unavailable_snapshot(path, season,
                    lambda path, frame: self.manifest_for(path, season, frame, dataset),
                    message="This package does not advertise a published snapshot for the selected season.")
            try:
                raw = loaders[dataset]([loader_season(dataset, season)], return_as_pandas=False)
            except Exception as error:
                if not missing_source(error, provider_errors=(SeasonNotFoundError,)):
                    raise
                # SportsDataverse's release catalog can lag its loader
                # metadata. An unavailable optional season must not discard
                # core datasets that loaded successfully in the same job.
                logger.info(
                    "nba_dataset_season_unavailable dataset=%s season=%d reason=%s",
                    dataset,
                    season,
                    error,
                )
                path = self.data_dir / f"{dataset}_{season}.parquet"
                return index, unavailable_snapshot(path, season,
                    lambda path, frame: self.manifest_for(path, season, frame, dataset))
            if progress_callback:
                progress_callback("processing", dataset, season, index, len(work))
            frame = raw if isinstance(raw, pl.DataFrame) else pl.from_pandas(raw)
            if dataset in NBA_STATS_START_YEAR_DATASETS and "season" in frame.columns:
                # The published asset stamps its END year; keep it (normalize overwrites season) so research
                # can verify the season and reuse this package instead of downloading it again.
                frame = frame.filter(pl.col("season").cast(pl.Int64, strict=False) == season).with_columns(
                    pl.col("season").cast(pl.Int64, strict=False).alias("source_season"))
                if frame.is_empty():
                    path = self.data_dir / f"{dataset}_{season}.parquet"
                    return index, unavailable_snapshot(path, season,
                        lambda path, frame: self.manifest_for(path, season, frame, dataset),
                        message="The published season stamp does not match the requested season.")
            if frame.is_empty():
                path = self.data_dir / f"{dataset}_{season}.parquet"
                return index, unavailable_snapshot(path, season,
                    lambda path, frame: self.manifest_for(path, season, frame, dataset))
            frame = self.normalize(frame, season, dataset)
            path = self.data_dir / f"{dataset}_{season}.parquet"
            frame.write_parquet(path)
            manifest = self.manifest_for(path, season, frame, dataset)
            logger.info(
                "dataset_item_acquired sport=nba dataset=%s season=%s bytes=%d duration_ms=%d",
                dataset,
                season,
                path.stat().st_size,
                round((perf_counter() - item_started_at) * 1000),
            )
            return index, manifest

        workers = min(self.settings.dataset_sync_concurrency, len(pending))
        if workers:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="nba-sync") as executor:
                futures = {
                    executor.submit(acquire, index, season, dataset): (season, dataset)
                    for index, season, dataset in pending
                }
                for future in as_completed(futures):
                    season, dataset = futures[future]
                    index, manifest = future.result()
                    completed += 1
                    if manifest is None:
                        if progress_callback:
                            progress_callback("skipped", dataset, season, completed, len(work))
                        continue
                    manifests_by_index[index] = manifest
                    if progress_callback:
                        progress_callback("skipped" if manifest.coverage.get("source_unavailable") else "downloaded",
                                          dataset, season, completed, len(work))
                    if manifest_callback:
                        manifest_callback(manifest)

        manifests = [manifests_by_index[index] for index in sorted(manifests_by_index)]
        if not manifests and not any((dataset, season) in skipped for season, dataset in work):
            raise ValueError(
                "none of the selected NBA datasets are available for the selected seasons; choose a supported season or include a core dataset"
            )
        return manifests

    @staticmethod
    def normalize(frame: pl.DataFrame, season: int, dataset: str) -> pl.DataFrame:
        aliases: dict[str, tuple[str, ...]] = {
            "play_id": ("sequence_number", "game_play_number", "action_number", "action_id", "id"),
            "description": ("text", "short_description", "description"),
            "period": ("period", "period_number", "qtr"),
            "clock": ("clock_display_value", "time", "clock"),
            "player_id": ("athlete_id", "person_id"),
            "player_name": ("athlete_display_name", "athlete_name_1", "player_name", "display_name", "full_name", "player"),
            "team_abbreviation": ("team_tricode", "team_abbrev", "team_abbreviation"),
            "game_date": ("game_date", "date", "start_date"),
            "home_team_abbrev": ("home_team_abbrev", "home_abbreviation", "home_team_abbreviation"),
            "away_team_abbrev": ("away_team_abbrev", "away_abbreviation", "away_team_abbreviation"),
            "coordinate_x": ("coordinate_x", "coordinate_x_raw"),
            "coordinate_y": ("coordinate_y", "coordinate_y_raw"),
        }
        expressions: list[pl.Expr] = [pl.lit(season).cast(pl.Int32).alias("season")]
        columns = set(frame.collect_schema().names()) if isinstance(frame, pl.LazyFrame) else set(frame.columns)
        for target, candidates in aliases.items():
            if target in columns:
                continue
            source = next((candidate for candidate in candidates if candidate in columns), None)
            if source:
                expressions.append(pl.col(source).alias(target))
        frame = frame.with_columns(expressions)
        frame = normalize_season_phase(frame)
        columns = set(frame.collect_schema().names()) if isinstance(frame, pl.LazyFrame) else set(frame.columns)
        if dataset == "play_by_play" and "team_abbreviation" not in columns:
            required = {"team_id", "home_team_id", "away_team_id", "home_team_abbrev", "away_team_abbrev"}
            if required.issubset(columns):
                frame = frame.with_columns(
                    pl.when(pl.col("team_id") == pl.col("home_team_id"))
                    .then(pl.col("home_team_abbrev"))
                    .when(pl.col("team_id") == pl.col("away_team_id"))
                    .then(pl.col("away_team_abbrev"))
                    .otherwise(None)
                    .alias("team_abbreviation")
                )
        id_columns = [column for column in columns if column == "game_id" or column.endswith("_id")]
        if id_columns:
            frame = frame.with_columns([pl.col(column).cast(pl.String, strict=False) for column in id_columns])
        return frame

    def register_local(self, path: Path, season: int, dataset: str = "play_by_play") -> DatasetManifest:
        if dataset not in NBA_ALL_DATASETS:
            raise ValueError(f"unsupported SportsDataverse NBA dataset: {dataset}")
        frame = self.normalize(pl.read_parquet(path), season, dataset)
        target = self.data_dir / f"{dataset}_{season}.parquet"
        if path.resolve() != target.resolve():
            frame.write_parquet(target)
        return self.manifest_for(target, season, frame, dataset)

    def manifest_for(self, path: Path, season: int, frame: pl.DataFrame | None = None, dataset: str = "play_by_play") -> DatasetManifest:
        if frame is None:
            scan = pl.scan_parquet(path)
            row_count, columns = scan.select(pl.len()).collect().item(), scan.collect_schema().names()
        else:
            row_count, columns = frame.height, frame.columns
        checksum = sha256_file(path)
        stat = path.stat()
        _loader, _minimum, release, available_seasons = NBA_ALL_DATASETS[dataset]
        payload = {
            "sport": self.sport_id,
            "dataset": dataset,
            "season": season,
            "sha256": checksum,
            "rows": row_count,
            "columns": columns,
        }
        try:
            package_version = importlib.metadata.version("sportsdataverse")
        except importlib.metadata.PackageNotFoundError:
            package_version = "unknown"
        return DatasetManifest(
            manifest_id=stable_id("dataset", payload),
            sport=self.sport_id,
            dataset=dataset,
            season=season,
            source_url=(
                f"https://github.com/sportsdataverse/sportsdataverse-data/releases/tag/{release}"
                if available_seasons
                else "https://py.sportsdataverse.org/docs/nba/"
            ),
            sha256=checksum,
            row_count=row_count,
            columns=columns,
            package_version=package_version,
            license=NBA_LICENSE,
            attribution=NBA_ATTRIBUTION,
            local_path=str(path.resolve()),
            file_size=stat.st_size,
            modified_ns=stat.st_mtime_ns,
            coverage={SEASON_LABEL_MARKER: 1} if dataset in NBA_STATS_START_YEAR_DATASETS else {},
        )

    def load(self, manifest: DatasetManifest, columns=None, predicate: pl.Expr | None = None) -> pl.DataFrame:
        if manifest.sport != self.sport_id:
            raise ValueError(f"cannot load {manifest.sport} data with the NBA connector")
        return self._reader.load(manifest, columns, predicate)

    def clear_cache(self) -> None:
        self._reader.clear_cache()
