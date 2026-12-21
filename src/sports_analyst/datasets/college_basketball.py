"""SportsDataverse college basketball releases (men's today; women's uses the same families under ``wbb``).

Every file is national: one parquet per season covering every Division I game. Box scores, schedules, standings and
conference membership are small (about 1-4 MB a season) and are the default download. Play-by-play (about 100 MB a
season for the men's game), shots, ratings and NCAA lineups are fetched only when an analysis needs them.
"""

from __future__ import annotations

import importlib.metadata
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from time import perf_counter
from typing import NamedTuple

import polars as pl

from sports_analyst.config import Settings, get_settings
from sports_analyst.datasets.availability import missing_source, unavailable_snapshot
from sports_analyst.datasets.nba import SportsDataverseNBAConnector
from sports_analyst.datasets.optional import load_optional_module
from sports_analyst.datasets.snapshots import SnapshotReader, sha256_file
from sports_analyst.models import DatasetManifest, stable_id

logger = logging.getLogger(__name__)

RELEASES_URL = "https://github.com/sportsdataverse/sportsdataverse-data/releases/tag"
LICENSE = "See the source release metadata for the selected dataset."


@dataclass(frozen=True)
class CollegeLeague:
    """One college basketball league's naming in SportsDataverse (``mbb`` men, ``wbb`` women)."""

    sport_id: str
    label: str
    espn_release: str  # ESPN release family prefix
    first_season: int

    @property
    def code(self) -> str:
        return self.sport_id

    @property
    def attribution(self) -> str:
        return f"Data loaded through SportsDataverse from its published {self.label.lower()} data releases."


MENS = CollegeLeague("mbb", "Men's college basketball", "espn_mens_college_basketball", 2003)
# Women's seasons before 2015-16 were played in halves under other foul rules, so the women's tab starts with 2016.
WOMENS = CollegeLeague("wbb", "Women's college basketball", "espn_womens_college_basketball", 2016)
LEAGUES = {league.sport_id: league for league in (MENS, WOMENS)}


class CollegeDatasetDefinition(NamedTuple):
    loader: str
    minimum: int
    release: str
    description: str


def latest_game_season(today: date | None = None) -> int:
    """END year of the newest season with game files. College seasons tip off in early November."""
    today = today or datetime.now(UTC).date()
    return today.year + int(today.month >= 11)


def latest_listing_season(today: date | None = None) -> int:
    """END year of the newest season with schedules and conference membership (published from late summer)."""
    today = today or datetime.now(UTC).date()
    return today.year + int(today.month >= 8)


LISTING_DATASETS = frozenset({"schedules", "conferences", "rosters"})


def dataset_definitions(league: CollegeLeague) -> dict[str, CollegeDatasetDefinition]:
    p, espn = league.code, league.espn_release
    definitions = {
        "schedules": CollegeDatasetDefinition(f"load_{p}_schedule", 2003, f"{espn}_schedules", "Game dates, sites and season phases."),
        "team_boxscores": CollegeDatasetDefinition(f"load_{p}_team_boxscore", 2003, f"{espn}_team_boxscores",
                                                   "Team box scores for every game."),
        "player_boxscores": CollegeDatasetDefinition(f"load_{p}_player_boxscore", 2003, f"{espn}_player_boxscores",
                                                     "Player box scores for every game."),
        "standings": CollegeDatasetDefinition(f"load_{p}_standings", 2003, f"{espn}_standings", "Conference and overall records."),
        "conferences": CollegeDatasetDefinition(f"load_{p}_team_group_seasons", 2002, f"{p}_groups",
                                                "Each Division I team's conference for the season."),
        "play_by_play": CollegeDatasetDefinition(f"load_{p}_pbp", 2003, f"{espn}_pbp", "Recorded events for play evidence."),
        "shots": CollegeDatasetDefinition(f"load_{p}_shots", 2003, f"{espn}_shots", "Shot locations where ESPN charted them."),
        "game_rosters": CollegeDatasetDefinition(f"load_{p}_game_rosters", 2003, f"{espn}_game_rosters", "Players listed for each game."),
        "rosters": CollegeDatasetDefinition(f"load_{p}_rosters", 2025, f"{espn}_rosters", "Season rosters with class and height."),
        "team_season_stats": CollegeDatasetDefinition(f"load_{p}_team_season_stats", 2003, f"{espn}_team_season_stats",
                                                      "ESPN's published team season statistics."),
        "player_season_stats": CollegeDatasetDefinition(f"load_{p}_player_season_stats", 2003, f"{espn}_player_season_stats",
                                                        "ESPN's published player season statistics."),
        "ratings": CollegeDatasetDefinition(f"load_{p}_ratings", 2006, f"{p}_ratings",
                                            "SportsDataverse adjusted offense, defense and tempo ratings."),
        "player_value": CollegeDatasetDefinition(f"load_{p}_player_value", 2006, f"{p}_player_value",
                                                 "SportsDataverse box plus/minus."),
        "lineups": CollegeDatasetDefinition(f"load_ncaa_{p}_lineups", 2010, f"ncaa_{p}_lineups",
                                            "Five-player stints from NCAA play-by-play, matched to ESPN games and players."),
        "possessions": CollegeDatasetDefinition(f"load_ncaa_{p}_possessions", 2010, f"ncaa_{p}_possessions",
                                                "Possessions from NCAA play-by-play."),
    }
    return {name: item._replace(minimum=max(item.minimum, league.first_season)) for name, item in definitions.items()}


# Small national files that make the tab usable; everything else is fetched when an analysis asks for it.
DEFAULT_DATASETS = ["schedules", "team_boxscores", "player_boxscores", "standings", "conferences"]


def available_seasons(dataset: str, definition: CollegeDatasetDefinition, today: date | None = None) -> tuple[int, ...]:
    last = latest_listing_season(today) if dataset in LISTING_DATASETS else latest_game_season(today)
    return tuple(range(definition.minimum, last + 1))


class CollegeBasketballConnector:
    """National season files for one college league; the layout mirrors the NBA connector."""

    def __init__(self, settings: Settings | None = None, league: CollegeLeague = MENS) -> None:
        self.league = league
        self.sport_id = league.sport_id
        self.settings = settings or get_settings()
        self.settings.ensure_directories()
        self.data_dir = self.settings.data_dir / "raw" / self.sport_id
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._reader = SnapshotReader(self.settings, self.data_dir)
        self.datasets = dataset_definitions(league)

    def dataset_available_seasons(self) -> dict[str, tuple[int, ...]]:
        return {name: available_seasons(name, definition) for name, definition in self.datasets.items()}

    def _loader(self, dataset: str) -> Callable[..., object]:
        module = load_optional_module(f"sportsdataverse.{self.league.code}.{self.league.code}_loaders",
                                      f"{self.league.label} dataset sync")
        return getattr(module, self.datasets[dataset].loader)

    def sync(
        self,
        seasons: list[int],
        datasets: list[str] | None = None,
        progress_callback: Callable[[str, str, int, int, int], None] | None = None,
        manifest_callback: Callable[[DatasetManifest], None] | None = None,
        skip: set[tuple[str, int]] | None = None,
    ) -> list[DatasetManifest]:
        selected = list(dict.fromkeys(datasets or DEFAULT_DATASETS))
        unknown = sorted(set(selected) - set(self.datasets))
        if unknown:
            raise ValueError(f"unsupported {self.league.label} datasets: {unknown}")
        work = [(season, dataset) for season in sorted(set(seasons)) for dataset in selected]
        if not work:
            raise ValueError(f"choose at least one {self.league.label.lower()} season and dataset")
        skipped = skip or set()
        completed = 0
        pending: list[tuple[int, int, str]] = []
        for index, (season, dataset) in enumerate(work):
            if (dataset, season) in skipped:
                completed += 1
                if progress_callback:
                    progress_callback("available", dataset, season, completed, len(work))
                continue
            pending.append((index, season, dataset))
        if not pending:
            return []
        from sportsdataverse.errors import SeasonNotFoundError

        seasons_by_dataset = self.dataset_available_seasons()

        def acquire(index: int, season: int, dataset: str) -> tuple[int, DatasetManifest]:
            started = perf_counter()
            path = self.data_dir / f"{dataset}_{season}.parquet"
            # Clearing downloaded data removes this folder while the connector lives on, so recreate it per file.
            path.parent.mkdir(parents=True, exist_ok=True)
            if progress_callback:
                progress_callback("downloading", dataset, season, index, len(work))
            if season not in seasons_by_dataset[dataset]:
                return index, unavailable_snapshot(path, season, lambda target, frame: self.manifest_for(target, season, frame, dataset),
                                                   message="This dataset does not cover the selected season.")
            try:
                raw = self._loader(dataset)([season], return_as_pandas=False)
            except Exception as error:
                if not missing_source(error, provider_errors=(SeasonNotFoundError,)):
                    raise
                logger.info("college_dataset_season_unavailable sport=%s dataset=%s season=%d reason=%s",
                            self.sport_id, dataset, season, error)
                return index, unavailable_snapshot(path, season, lambda target, frame: self.manifest_for(target, season, frame, dataset))
            frame = raw if isinstance(raw, pl.DataFrame) else pl.from_pandas(raw)
            if dataset == "lineups" and not frame.is_empty():
                frame = self._espn_lineups(frame, season)
            if frame.is_empty():
                # The release skips a season it has no asset for (for example play-by-play in 2004-05).
                return index, unavailable_snapshot(path, season, lambda target, frame: self.manifest_for(target, season, frame, dataset))
            if progress_callback:
                progress_callback("processing", dataset, season, index, len(work))
            frame = self.normalize(frame, season, dataset)
            frame.write_parquet(path)
            manifest = self.manifest_for(path, season, frame, dataset)
            logger.info("dataset_item_acquired sport=%s dataset=%s season=%s bytes=%d duration_ms=%d", self.sport_id, dataset, season,
                        path.stat().st_size, round((perf_counter() - started) * 1000))
            return index, manifest

        manifests: dict[int, DatasetManifest] = {}
        workers = max(1, min(self.settings.dataset_sync_concurrency, len(pending)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=f"{self.sport_id}-sync") as executor:
            futures = {executor.submit(acquire, index, season, dataset): (season, dataset) for index, season, dataset in pending}
            for future in as_completed(futures):
                season, dataset = futures[future]
                index, manifest = future.result()
                completed += 1
                manifests[index] = manifest
                if progress_callback:
                    progress_callback("skipped" if manifest.coverage.get("source_unavailable") else "downloaded",
                                      dataset, season, completed, len(work))
                if manifest_callback:
                    manifest_callback(manifest)
        return [manifests[index] for index in sorted(manifests)]

    def _espn_lineups(self, frame: pl.DataFrame, season: int) -> pl.DataFrame:
        """Re-key NCAA stints to ESPN ids with SportsDataverse's crosswalks and the season's ESPN schedule."""
        from sports_analyst.datasets.college_lineups import espn_stints

        code = self.league.code
        crosswalk = load_optional_module(f"sportsdataverse.{code}.{code}_ncaa_espn_crosswalk", f"{self.league.label} lineup sync")
        local = self.data_dir / f"schedules_{season}.parquet"
        schedule = pl.read_parquet(local) if local.exists() else self._loader("schedules")([season], return_as_pandas=False)
        schedule = schedule if isinstance(schedule, pl.DataFrame) else pl.from_pandas(schedule)
        teams = crosswalk.ncaa_espn_team_crosswalk(code)
        players = crosswalk.ncaa_espn_player_crosswalk(season, code)
        return espn_stints(frame, teams, players, schedule, season)

    @staticmethod
    def normalize(frame: pl.DataFrame, season: int, dataset: str) -> pl.DataFrame:
        """The NBA connector's ESPN column aliases apply unchanged: both leagues come from the same ESPN release shape."""
        if dataset == "lineups":  # Already ESPN-keyed by _espn_lineups.
            return frame
        if dataset == "conferences":
            return frame.with_columns(pl.lit(season).cast(pl.Int32).alias("season"),
                                      *[pl.col(column).cast(pl.String) for column in ("team_id", "conference_id") if column in frame.columns])
        return SportsDataverseNBAConnector.normalize(frame, season, dataset)

    def game_play_by_play(self, game_id: str, season: int) -> tuple[pl.DataFrame, DatasetManifest] | None:
        """One game's play-by-play from ESPN, for browsing a game whose season file is not downloaded (~100 MB).

        Cached per game under ``games/``; never registered as the season's play-by-play, so analyses still use the
        season file.
        """
        path = self.data_dir / "games" / str(season) / f"{game_id}.parquet"
        if not path.exists():
            module = load_optional_module(f"sportsdataverse.{self.league.code}", f"{self.league.label} game play-by-play")
            frame = getattr(module, f"espn_{self.league.code}_pbp")(int(game_id))
            frame = frame if isinstance(frame, pl.DataFrame) else pl.from_pandas(frame)
            if frame.is_empty():
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            self.normalize(frame, season, "play_by_play").write_parquet(path)
        frame = pl.read_parquet(path)
        return frame, self.manifest_for(path, season, frame, "play_by_play")

    def register_local(self, path: Path, season: int, dataset: str = "play_by_play") -> DatasetManifest:
        if dataset not in self.datasets:
            raise ValueError(f"unsupported {self.league.label} dataset: {dataset}")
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
        payload = {"sport": self.sport_id, "dataset": dataset, "season": season, "sha256": checksum, "rows": row_count, "columns": columns}
        try:
            package_version = importlib.metadata.version("sportsdataverse")
        except importlib.metadata.PackageNotFoundError:
            package_version = "unknown"
        coverage: dict[str, int] = {}
        if frame is not None and "game_id" in frame.columns and dataset in {"team_boxscores", "player_boxscores", "schedules", "lineups"}:
            # 2003-04 releases hold only a handful of games; the game count lets the app say so.
            coverage["games"] = frame.get_column("game_id").n_unique()
        return DatasetManifest(
            manifest_id=stable_id("dataset", payload), sport=self.sport_id, dataset=dataset, season=season,
            source_url=f"{RELEASES_URL}/{self.datasets[dataset].release}", sha256=checksum, row_count=row_count, columns=columns,
            package_version=package_version, license=LICENSE, attribution=self.league.attribution, local_path=str(path.resolve()),
            file_size=stat.st_size, modified_ns=stat.st_mtime_ns, coverage=coverage,
        )

    def load(self, manifest: DatasetManifest, columns=None, predicate: pl.Expr | None = None) -> pl.DataFrame:
        if manifest.sport != self.sport_id:
            raise ValueError(f"cannot load {manifest.sport} data with the {self.league.label} connector")
        return self._reader.load(manifest, columns, predicate)

    def clear_cache(self) -> None:
        self._reader.clear_cache()
