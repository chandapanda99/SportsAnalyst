"""Local ESPN soccer match snapshots using the endpoints catalogued by Sports Dataverse."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import logging
import re
from collections.abc import Callable
from concurrent.futures import as_completed
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from sports_analyst.analysis.research.state import ContextPool as ThreadPoolExecutor
from sports_analyst.config import Settings, get_settings
from sports_analyst.datasets.availability import completed_games, missing_source, unavailable_snapshot
from sports_analyst.datasets.errors import FixtureDiscoveryError
from sports_analyst.datasets.optional import OptionalDependencyError, load_optional_module
from sports_analyst.datasets.snapshots import SnapshotReader, sha256_file
from sports_analyst.datasets.soccer.catalog import (
    SOCCER_COMPETITIONS,
    SOCCER_DATASETS,
    SOCCER_DEFAULT_DATASETS,
    soccer_season_label,
)
from sports_analyst.datasets.soccer.expected_goals import CORE_ROOT, ExpectedGoalsSource
from sports_analyst.datasets.soccer.expected_goals import coverage as xg_coverage
from sports_analyst.datasets.soccer.season_statistics import FIELDS, SeasonStatisticsSource
from sports_analyst.datasets.soccer.squad import SquadPositions
from sports_analyst.datasets.soccer.statistics import ALIASES, number
from sports_analyst.models import DatasetManifest, stable_id

logger = logging.getLogger(__name__)

def _stat_column(name: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name.replace("-", "_")).lower()


def _snapshot_order(frame: pl.DataFrame, dataset: str) -> pl.DataFrame:
    """Canonicalize small normalized match tables before content hashing/publication."""
    keys = {
        "play_by_play": ["date", "event_id"],
        "key_events": ["game_id", "event_sequence", "id"],
        "lineups": ["game_id", "team_id", "athlete_id"],
    }.get(dataset, ["game_id", "team_id", "athlete_id"])
    keys = [key for key in keys if key in frame.columns]
    columns = sorted(frame.columns)
    # Scalar tie-breakers stabilize bytes without discarding conflicting observations.
    ties = [key for key in columns if key not in keys and not frame.schema[key].is_nested()]
    ordered = frame.select(columns)
    return ordered.sort([*keys, *ties], nulls_last=True) if keys or ties else ordered


def _months(competition: str, season: int):
    first = date(season, 1, 1) if SOCCER_COMPETITIONS[competition][1] else date(season - 1, 7, 1)
    last = date(season, 12, 31) if SOCCER_COMPETITIONS[competition][1] else date(season, 6, 30)
    cursor = first
    while cursor <= last:
        next_month = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
        yield f"{cursor:%Y%m}"
        cursor = next_month


class SportsDataverseSoccerConnector:
    sport_id = "soccer"

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.settings.ensure_directories()
        self.data_dir = self.settings.data_dir / "raw" / "soccer"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._reader = SnapshotReader(self.settings, self.data_dir)
        self._fixture_coverage: dict[tuple[str, int], tuple[int, int]] = {}
        self.source_cache = None
        self.expected_goals = ExpectedGoalsSource(self.data_dir, self.settings.dataset_sync_concurrency)
        self.season_statistics = SeasonStatisticsSource(self.data_dir)
        self.squads = SquadPositions(self.data_dir)

    @staticmethod
    def _request(competition: str, endpoint: str, params: dict[str, str | int]) -> dict[str, Any]:
        from urllib.parse import urlencode

        from sports_analyst.analysis.research.state import ACTIVE_BUDGET, budget_json

        if ACTIVE_BUDGET.get() is not None:
            if competition not in SOCCER_COMPETITIONS or endpoint not in {"teams", "scoreboard", "summary"}:
                raise ValueError("Unsupported budgeted soccer endpoint")
            return budget_json(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{competition}/{endpoint}?{urlencode(params)}")
        soccer = load_optional_module("sportsdataverse.soccer", "Soccer dataset sync")
        SportsDataverseError = load_optional_module("sportsdataverse.errors", "Soccer dataset sync").SportsDataverseError

        arguments = {"event_id" if name == "event" else name: value for name, value in params.items()}
        try:
            function = "espn_soccer_teams_site" if endpoint == "teams" else f"espn_soccer_{endpoint}"
            return getattr(soccer, function)(
                league=competition, return_parsed=False, timeout=30, num_retries=2, **arguments,
            )
        except SportsDataverseError as error:
            raise OSError(str(error)) from error

    def team_directory(self, competition):
        if competition not in SOCCER_COMPETITIONS:
            raise ValueError("Select a supported soccer competition")
        key = f"{competition}/reference/teams.json"
        cached = self.source_cache._cached(key, 86400) if self.source_cache else None
        if cached is None:
            raw = self._request(competition, "teams", {"limit": 100})
            records = [item.get("team", item) for sport in raw.get("sports", [])
                       for league in sport.get("leagues", []) for item in league.get("teams", [])]
            if not records or len(records) > 100:
                raise ValueError("Soccer team directory is unavailable or exceeds its supported bound")
            cached = {"teams": [{"value": str(item["id"]), "label": item.get("displayName") or str(item["id"])}
                                for item in records if str(item.get("id", "")).isdigit()]}
            if not cached["teams"]:
                raise ValueError("No verified soccer team IDs were returned")
            if self.source_cache:
                self.source_cache.store(key, cached)
        return cached["teams"]

    @staticmethod
    def _parse_scoreboard(payload: dict[str, Any]) -> pl.DataFrame:
        rows = []
        for event in payload.get("events") or []:
            game = (event.get("competitions") or [{}])[0]
            competitors = game.get("competitors") or []
            home = next((item for item in competitors if item.get("homeAway") == "home"), {})
            away = next((item for item in competitors if item.get("homeAway") == "away"), {})
            status = ((event.get("status") or game.get("status") or {}).get("type") or {})
            stage = (event.get("season") or {}).get("slug")
            rows.append({
                "event_id": str(event.get("id") or ""), "date": event.get("date"),
                "home_team_id": str((home.get("team") or {}).get("id") or ""),
                "away_team_id": str((away.get("team") or {}).get("id") or ""),
                "home_team": (home.get("team") or {}).get("displayName"),
                "away_team": (away.get("team") or {}).get("displayName"),
                "home_score": home.get("score"), "away_score": away.get("score"),
                "status": "STATUS_FINAL" if status.get("completed") else status.get("name"),
                "competition_stage": stage,
                "match_status_detail": status.get("detail") or status.get("description"),
                "match_notes": " · ".join(str(note.get("text") or note.get("headline") or "") for note in game.get("notes") or []),
                "home_shootout_score": home.get("shootoutScore"),
                "away_shootout_score": away.get("shootoutScore"),
            })
        return pl.DataFrame(rows) if rows else pl.DataFrame()

    @staticmethod
    def _parse_summary(payload: dict[str, Any], section: str) -> pl.DataFrame:
        rows: list[dict[str, Any]] = []
        if section == "team_stats":
            for entry in (payload.get("boxscore") or {}).get("teams") or []:
                team = entry.get("team") or {}
                row = {"team_id": str(team.get("id") or ""), "team_name": team.get("displayName")}
                for stat in entry.get("statistics") or []:
                    name = stat.get("name")
                    if name:
                        column = _stat_column(str(name))
                        row[column] = stat.get("displayValue", stat.get("value"))
                        canonical = ALIASES.get(column, column)
                        value = number(stat.get("value", stat.get("displayValue")))
                        if value is not None:
                            row[canonical] = value
                rows.append(row)
        elif section == "lineups":
            from sports_analyst.datasets.soccer.recap import lineup_position

            for entry in payload.get("rosters") or []:
                for player in entry.get("roster") or []:
                    athlete = player.get("athlete") or {}
                    rows.append({"team_id": str((entry.get("team") or {}).get("id") or ""),
                                 "athlete": athlete.get("displayName"), "athlete_id": str(athlete.get("id") or ""),
                                 "position": lineup_position(player),
                                 "starter": player.get("starter")})
        elif section == "key_events":
            from sports_analyst.datasets.soccer.recap import native_context, roster_identity

            roster = {str(player.get("athlete", {}).get("id") or ""): player
                      for entry in payload.get("rosters") or [] for player in entry.get("roster") or []}
            for sequence, event in enumerate(payload.get("keyEvents") or []):
                participants = event.get("participants") or []
                athlete = (participants[0].get("athlete") or {}) if participants else {}
                incoming, outgoing = "", ""
                if "substitution" in str((event.get("type") or {}).get("text") or "").lower():
                    # Explicit roster relationships establish direction; participant order alone does not.
                    for participant in participants:
                        person = participant.get("athlete") or {}
                        player = roster.get(str(person.get("id") or ""), {})
                        for field, is_incoming in (("subbedInFor", True), ("subbedOutFor", False)):
                            related = player.get(field)
                            if related:
                                related_athlete = (related.get("athlete") or related) if isinstance(related, dict) else {}
                                related_id = str(related_athlete.get("id") or "") if isinstance(related, dict) else str(related)
                                other = roster.get(related_id, {}).get("athlete", {})
                                other_name = other.get("displayName") or related_athlete.get("displayName") or ""
                                name = person.get("displayName") or ""
                                incoming, outgoing = (name, other_name) if is_incoming else (other_name, name)
                    # ESPN's complete text explicitly states "A replaces B".
                    replacement = re.search(r"(?:^|\.\s)([^.]+?) replaces ([^.]+)", str(event.get("text") or ""))
                    if replacement:
                        incoming, outgoing = replacement.group(1).strip(), replacement.group(2).strip()
                rows.append({"id": str(event.get("id") or ""), "event_sequence": sequence,
                             **native_context(event, payload.get("commentary") or []),
                             **roster_identity(payload, str(athlete.get("id") or ""), str((event.get("team") or {}).get("id") or "")),
                             "type": (event.get("type") or {}).get("text"),
                             "text": event.get("text"), "clock": (event.get("clock") or {}).get("displayValue"),
                             "team_id": str((event.get("team") or {}).get("id") or ""),
                             "scoring_play": bool(event.get("scoringPlay")) and not (
                                 "shootout" in str((event.get("type") or {}).get("text") or "").lower()
                                 or (event.get("period") or {}).get("number") == 5),
                             "athlete_id": str(athlete.get("id") or ""), "athlete_name": athlete.get("displayName"),
                             "player_in": incoming or "", "player_out": outgoing or ""})
        return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()

    def _scoreboard(self, competition: str, season: int,
                    progress: Callable[[int, int], None] | None = None) -> pl.DataFrame:
        frames = []
        intervals = list(_months(competition, season))
        successful = 0
        last_error = None
        for index, interval in enumerate(intervals, 1):
            try:
                frame = self._parse_scoreboard(self._request(competition, "scoreboard", {"dates": interval, "limit": 500}))
                successful += 1
                if isinstance(frame, pl.DataFrame) and not frame.is_empty():
                    frames.append(frame)
            except OptionalDependencyError:
                raise
            except Exception as error:
                last_error = error
                logger.warning("soccer_scoreboard_unavailable competition=%s interval=%s error=%s", competition, interval, error)
            if progress:
                progress(index, len(intervals))
        self._fixture_coverage[(competition, season)] = (successful, len(intervals))
        if not frames:
            raise FixtureDiscoveryError(f"No fixtures were returned for {competition} {soccer_season_label(competition, season)}") from last_error
        frame = pl.concat(frames, how="diagonal_relaxed").filter(
            pl.col("event_id").str.contains(r"^\d+$")
        ).unique(subset=["event_id"], keep="last").sort(["date", "event_id"], nulls_last=True)
        return frame.with_columns(pl.lit(season).alias("season"), pl.lit(competition).alias("competition"))

    def _summary(self, competition: str, season: int, event_id: str, *, refresh: bool = False) -> dict[str, Any]:
        if self.source_cache is None:
            return self._summary_local(competition, season, event_id, refresh=refresh)
        if not event_id.isdigit() or competition not in SOCCER_COMPETITIONS:
            raise ValueError("Invalid soccer match scope")
        key = f"{competition}/{season}/shared-events/{event_id}.json"
        with self.source_cache.lease(f"soccer-summary:{competition}:{season}:{event_id}", seconds=180):
            # Coalesce hot current-season refreshes, while historical successes persist.
            cached = self.source_cache._cached(key, 5 if refresh else 365 * 86400)
            if cached is not None:
                return cached
            raw = self._summary_local(competition, season, event_id, refresh=refresh)
            self.source_cache.store(key, raw)
            return raw

    def _summary_local(self, competition: str, season: int, event_id: str, *, refresh: bool = False) -> dict[str, Any]:
        if not event_id.isdigit():
            raise ValueError("Invalid ESPN soccer event ID")
        checkpoint = self.data_dir / competition / str(season) / "events" / f"{event_id}.json"
        if checkpoint.exists() and not refresh:
            try:
                cached = json.loads(checkpoint.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and cached.get("header"):
                    return cached
            except (OSError, json.JSONDecodeError):
                logger.warning("soccer_summary_cache_invalid competition=%s event=%s", competition, event_id)
        raw = self._request(competition, "summary", {"event": event_id})
        if not isinstance(raw, dict) or not raw.get("header") or str(raw["header"].get("id", event_id)) != event_id:
            raise ValueError(f"Match {event_id} returned no summary header")
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(json.dumps(raw), encoding="utf-8")
        temporary.replace(checkpoint)
        return raw

    def sync(
        self,
        seasons: list[int],
        datasets: list[str] | None = None,
        progress_callback: Callable[[str, str, int, int, int], None] | None = None,
        manifest_callback: Callable[[DatasetManifest], None] | None = None,
        skip: set[tuple[str, int]] | None = None,
        *,
        competition: str | None = None,
        refresh_seasons: set[int] | None = None,
        progress_detail_callback: Callable[[str, str, int, int, int, float, str, bool], None] | None = None,
        team_id: str | None = None,
        include_expected_goals: bool = True,
    ) -> list[DatasetManifest]:
        if competition not in SOCCER_COMPETITIONS:
            raise ValueError(f"Unsupported soccer competition: {competition}")
        if team_id is not None and not team_id.isdigit():
            raise ValueError("Scoped soccer preparation requires a numeric ESPN team ID")
        selected = list(dict.fromkeys(datasets or SOCCER_DEFAULT_DATASETS))
        # Preserve legacy explicit xG sync requests; keep the separate snapshot
        # internally for independent coverage, retries and existing investigations.
        if include_expected_goals and "team_stats" in selected and "expected_goals" not in selected:
            selected.append("expected_goals")
        if set(selected) - (set(SOCCER_DATASETS) | {"expected_goals"}):
            raise ValueError(f"Unsupported soccer datasets: {sorted(set(selected) - set(SOCCER_DATASETS))}")
        if not seasons or any(year < 2000 or year > date.today().year + 1 for year in seasons):
            raise ValueError("Choose valid soccer seasons")
        produced = []
        work = [(year, dataset) for year in sorted(set(seasons)) for dataset in selected]
        completed = 0
        for season in sorted(set(seasons)):
            pending = [dataset for dataset in selected if (dataset, season) not in (skip or set())]
            if not pending:
                completed += len(selected)
                continue
            if "play_by_play" in selected and "play_by_play" not in pending and any(dataset != "play_by_play" for dataset in pending):
                pending.insert(0, "play_by_play")
            completed += len(selected) - len(pending)
            preparation_units = len(pending)
            summaries_requested = any(dataset in {"team_stats", "lineups", "key_events"} for dataset in pending)
            schedule_share = .2 if summaries_requested or "expected_goals" in pending else .95
            summary_share = .6 if "expected_goals" in pending else .95

            def detail(dataset: str, fraction: float, message: str, force: bool = False) -> None:
                if progress_detail_callback:
                    progress_detail_callback("downloading", dataset, season, completed, len(work),
                                             preparation_units * fraction, message, force)

            if progress_callback:
                progress_callback("downloading", "play_by_play", season, completed, len(work))
            schedule_progress = lambda done, total: detail(
                "play_by_play", schedule_share * done / max(total, 1),
                f"Season schedule · {done} of {total} months checked", done == total)
            schedule = (self._scoreboard(competition, season, schedule_progress) if progress_detail_callback
                        else self._scoreboard(competition, season))
            if team_id:
                schedule = schedule.filter((pl.col("home_team_id").cast(pl.String) == team_id)
                                           | (pl.col("away_team_id").cast(pl.String) == team_id))
                if schedule.is_empty():
                    raise FixtureDiscoveryError(f"No fixtures for the selected team in {competition} {season}")
            final = completed_games(schedule, status="status")
            ids = final.get_column("event_id").cast(pl.String).to_list()
            summaries: dict[str, dict] = {}
            failed_summaries = 0
            if summaries_requested and ids:
                workers = min(self.settings.dataset_sync_concurrency, len(ids), 8)
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="soccer-sync") as pool:
                    futures = {pool.submit(self._summary, competition, season, match,
                                           **({"refresh": True} if season in (refresh_seasons or set()) else {})): match for match in ids}
                    for index, future in enumerate(as_completed(futures), 1):
                        match = futures[future]
                        try:
                            summaries[match] = future.result()
                        except OptionalDependencyError:
                            raise
                        except Exception as error:
                            if not missing_source(error):
                                failed_summaries += 1
                            logger.warning("soccer_match_unavailable competition=%s event=%s error=%s", competition, match, error)
                        detail("play_by_play", .2 + (summary_share - .2) * index / len(ids),
                               f"Match details · {index} of {len(ids)} matches checked", index == len(ids))
            completed_ids = set(ids)
            fetched_ids = set(summaries) | {match for match in ids if (
                self.data_dir / competition / str(season) / "events" / f"{match}.json").exists()}
            schedule = schedule.with_columns(pl.Series("summary_status", [
                "fetched" if str(event_id) in fetched_ids else
                "unavailable" if str(event_id) in completed_ids and summaries_requested else
                "not_requested" if str(event_id) in completed_ids else "not_completed"
                for event_id in schedule.get_column("event_id").to_list()
            ]))
            frames: dict[str, pl.DataFrame] = {"play_by_play": schedule}
            analytics_coverages = {}
            understat = {}
            if "whoscored_events" in pending:
                from sports_analyst.datasets.soccer.whoscored import WhoScoredSource

                detail("whoscored_events", .2, "WhoScored spatial events · preparing provider", True)
                understat["whoscored_events"] = WhoScoredSource(self).publish(competition, season, final,
                    team_id=team_id, refresh=season in (refresh_seasons or set()),
                    progress=lambda done, total: detail("whoscored_events", .2 + .75 * done / max(total, 1),
                        f"WhoScored spatial events · {done} of {total} fixtures checked", done == total))
            understat_pending = [d for d in pending if d.startswith("understat_")]
            if understat_pending:
                from sports_analyst.datasets.soccer.understat import UnderstatSource

                detail(understat_pending[0], .2, "Understat xG and shots · preparing provider", True)
                understat.update({m.dataset: m for m in UnderstatSource(self).publish(
                    competition, season, final, understat_pending, team_id=team_id,
                    refresh=season in (refresh_seasons or set()),
                    progress=lambda done, total: detail(understat_pending[0], .2 + .75 * done / max(total, 1),
                        f"Understat xG and shots · {done} of {total} matched fixtures checked", done == total))})
            for dataset in pending:
                if dataset == "play_by_play":
                    continue
                if dataset in understat:
                    frames[dataset] = pl.DataFrame()
                    continue
                if dataset in {"match_analytics", "asa_analytics", "open_events", "match_players"}:
                    from sports_analyst.datasets.soccer.enrichment import SoccerEnrichment

                    enrichment = SoccerEnrichment(self)
                    if dataset == "open_events":
                        from sports_analyst.datasets.soccer.open_events import OpenEvents

                        prepare = OpenEvents(self).prepare
                    else:
                        prepare = enrichment.team_matches if dataset in {"match_analytics", "match_players"} else enrichment.asa_matches
                    frames[dataset], analytics_coverages[dataset] = prepare(
                        competition, season, final, refresh=season in (refresh_seasons or set()),
                        progress=lambda done, total, name=dataset: detail(name, .2 + .75 * done / max(total, 1),
                            f"Advanced match analytics · {done} of {total} matches checked", done == total))
                    if dataset == "match_players":
                        players = [{**person, "game_id": row["game_id"], "provider": "fotmob",
                                    "provider_game_id": row["provider_game_id"], "definition_version": row["definition_version"]}
                                   for row in frames[dataset].iter_rows(named=True) for person in json.loads(row["players_json"])]
                        frames[dataset] = pl.from_dicts(players, infer_schema_length=None) if players else pl.DataFrame()
                        analytics_coverages[dataset]["recorded_matches"] = frames[dataset]["game_id"].n_unique() if players else 0
                    continue
                if dataset == "expected_goals":
                    if progress_callback:
                        progress_callback("downloading", dataset, season, completed, len(work))
                    start_fraction = .6 if summaries_requested and ids else .2
                    def xg_progress(done: int, total: int) -> None:
                        detail("expected_goals", start_fraction + (.95 - start_fraction) * done / max(total, 1),
                               f"Team match reports · {done} of {total} checked", done == total)
                        if progress_callback and not progress_detail_callback:
                            progress_callback("processing", "expected_goals", season, completed, len(work))
                    try:
                        frames[dataset] = self.expected_goals.team_matches(
                            competition, season, final, progress_counts=xg_progress,
                            refresh=season in (refresh_seasons or set()))
                    except Exception as error:
                        if not missing_source(error):
                            raise
                        frames[dataset] = pl.DataFrame()
                    continue
                section = "key_events" if dataset == "key_events" else dataset
                parts = []
                for match, raw in summaries.items():
                    frame = self._parse_summary(raw, section)
                    if isinstance(frame, pl.DataFrame) and not frame.is_empty():
                        parts.append(frame.with_columns(pl.lit(match).alias("game_id")))
                    elif dataset == "key_events" and isinstance(raw.get("keyEvents"), list):
                        # A fetched summary with no key events is a verified zero,
                        # unlike a summary that could not be fetched at all.
                        parts.append(pl.DataFrame({"game_id": [match], "athlete_id": [""],
                                                   "type": [None], "text": [None],
                                                   "clock": [None], "scoring_play": [False]}))
                frames[dataset] = pl.concat(parts, how="diagonal_relaxed") if parts else pl.DataFrame()
                if dataset == "lineups" and {"team_id", "athlete_id"} <= set(frames[dataset].columns):
                    # Bench players have no match position; keep the squad's listed position beside it.
                    detail("lineups", .96, "Squad positions · checking team rosters", True)
                    source_season = season if SOCCER_COMPETITIONS[competition][1] else season - 1
                    listed = self.squads.positions(competition, season, source_season,
                                                   frames[dataset]["team_id"].cast(pl.String).unique().to_list(),
                                                   refresh=season in (refresh_seasons or set()))
                    frames[dataset] = frames[dataset].with_columns(
                        pl.col("athlete_id").cast(pl.String).replace_strict(listed, default=None, return_dtype=pl.String)
                        .alias("listed_position"))
            for dataset in pending:
                frame = frames[dataset]
                completed += 1
                if dataset in understat:
                    produced.append(understat[dataset])
                    if manifest_callback:
                        manifest_callback(understat[dataset])
                    if progress_callback:
                        progress_callback("downloaded", dataset, season, completed, len(work))
                    continue
                if dataset in {"match_analytics", "asa_analytics", "open_events", "match_players"}:
                    analytics_coverage = analytics_coverages[dataset]
                    provider = ("fotmob" if dataset in {"match_analytics", "match_players"} else
                                "asa" if dataset == "asa_analytics" else "statsbomb")
                    path = self.data_dir / competition / "analytics" / (team_id or "competition") / str(season) / f"{dataset}.parquet"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.exists():
                        previous = pl.read_parquet(path)
                        if "game_id" in previous.columns:
                            fresh_games = frame["game_id"].cast(pl.String).to_list() if "game_id" in frame.columns else []
                            previous = previous.filter(pl.col("game_id").cast(pl.String).is_in(ids)
                                                       & ~pl.col("game_id").cast(pl.String).is_in(fresh_games))
                            analytics_coverage["retained_matches"] = previous["game_id"].n_unique()
                            if not previous.is_empty():
                                frame = pl.concat([frame, previous], how="diagonal_relaxed") if frame.width else previous
                    frame = _snapshot_order(frame, dataset)
                    frame.write_parquet(path)
                    manifest = self.manifest_for(path, competition, season, dataset, frame,
                        analytics_coverage["recorded_matches"], len(ids), analytics_coverage["recorded_matches"],
                        partition_key=f"team:{team_id}" if team_id else None)
                    manifest = manifest.model_copy(update={"coverage": {**manifest.coverage, **analytics_coverage},
                        "resolution_version": ("soccer-open-1:" + hashlib.sha256(
                            json.dumps(sorted(frame["xt_model_sha256"].drop_nulls().unique().to_list())).encode()).hexdigest()
                            if dataset == "open_events" and "xt_model_sha256" in frame.columns else "soccer-context-1"),
                        "source_url": "https://www.fotmob.com/api/data/matchDetails" if provider == "fotmob" else
                            "https://app.americansocceranalysis.com/api/v1/" if provider == "asa" else "https://github.com/statsbomb/open-data",
                        "attribution": f"{provider.upper()} reported match analytics through SportsDataverse; ESPN fixture crosswalk.",
                        "license": f"See {provider.upper()} and upstream data terms; no redistribution rights inferred.",
                        "availability": "source_unavailable" if frame.is_empty() and len(ids) else "partial" if (
                            analytics_coverage["recorded_matches"] < len(ids) or analytics_coverage["failed_requests"]) else "available",
                        "availability_message": "Unmatched or failed matches remain explicit coverage gaps." if
                            analytics_coverage["recorded_matches"] < len(ids) else None})
                    produced.append(manifest)
                    if manifest_callback:
                        manifest_callback(manifest)
                    if progress_callback:
                        progress_callback("downloaded", dataset, season, completed, len(work))
                    continue
                if frame.is_empty():
                    path = self.data_dir / competition / str(season) / f"{dataset}.parquet"
                    if team_id:
                        path = self.data_dir / competition / "partitions" / "team" / team_id / str(season) / f"{dataset}.parquet"
                    fetched_count, expected_count = len(summaries), len(ids)
                    manifest = unavailable_snapshot(path, season,
                        lambda path, data, year=season, name=dataset, fetched=fetched_count, expected=expected_count:
                            self.manifest_for(path, competition, year, name, data, fetched, expected, 0,
                                              partition_key=f"team:{team_id}" if team_id else None),
                        message="No recorded data for this package in completed matches; missing values are not zero.")
                    if failed_summaries and dataset != "expected_goals":
                        manifest = manifest.model_copy(update={"availability": "download_failed",
                            "availability_message": "Match detail requests failed; retry to resume. Previously downloaded rows, if any, were retained.",
                            "coverage": {**manifest.coverage, "failed_requests": failed_summaries}})
                    produced.append(manifest)
                    if manifest_callback:
                        manifest_callback(manifest)
                    if progress_callback:
                        progress_callback("skipped", dataset, season, completed, len(work))
                    continue
                frame = frame.with_columns(pl.lit(season).alias("season"), pl.lit(competition).alias("competition"))
                path = self.data_dir / competition / str(season) / f"{dataset}.parquet"
                if team_id:
                    path = self.data_dir / competition / "partitions" / "team" / team_id / str(season) / f"{dataset}.parquet"
                path.parent.mkdir(parents=True, exist_ok=True)
                frame = _snapshot_order(frame, dataset)
                frame.write_parquet(path)
                completed_count, expected_count = (self._fixture_coverage.get((competition, season), (1, 1))
                                                   if dataset == "play_by_play" else (len(summaries), len(ids)))
                recorded_count = (frame.get_column("game_id").n_unique() if dataset != "play_by_play" and "game_id" in frame.columns else 0)
                manifest = self.manifest_for(path, competition, season, dataset, frame, completed_count, expected_count, recorded_count,
                                             partition_key=f"team:{team_id}" if team_id else None)
                if failed_summaries and dataset not in {"play_by_play", "expected_goals"}:
                    manifest = manifest.model_copy(update={"availability": "partial",
                        "availability_message": "Some match detail requests failed; retry to resume.",
                        "coverage": {**manifest.coverage, "failed_requests": failed_summaries}})
                produced.append(manifest)
                if manifest_callback:
                    manifest_callback(manifest)
                if progress_callback:
                    progress_callback("downloaded", dataset, season, completed, len(work))
        return produced

    def manifest_for(self, path: Path, competition: str, season: int, dataset: str, frame: pl.DataFrame,
                     completed_matches: int = 0, expected_matches: int = 0, recorded_matches: int = 0,
                     partition_key: str | None = None) -> DatasetManifest:
        checksum = sha256_file(path)
        stat = path.stat()
        coverage = ({"fetched_intervals": completed_matches, "expected_intervals": expected_matches}
                    if dataset == "play_by_play" else {"completed_matches": completed_matches, "expected_matches": expected_matches,
                                                       "recorded_matches": recorded_matches})
        if dataset == "expected_goals" or dataset.startswith("player_expected_goals_"):
            coverage = xg_coverage(frame, expected_matches)
        if dataset in {"team_stats", "match_analytics", "asa_analytics"}:
            coverage.update({f"{field}_rows": frame[field].is_not_null().sum() for field in frame.columns
                             if frame.schema[field].is_numeric() and field != "season"})
        incomplete = (bool(coverage.get("unavailable_requests") or coverage.get("failed_requests")) if dataset == "expected_goals" or dataset.startswith("player_expected_goals_")
                      else completed_matches < expected_matches)
        source_url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{competition}/"
        if dataset.startswith("player_game_logs_"):
            source_url = f"https://site.web.api.espn.com/apis/common/v3/sports/soccer/{competition}/athletes/{dataset.removeprefix('player_game_logs_')}/gamelog"
        elif dataset == "expected_goals" or dataset.startswith("player_expected_goals_"):
            source_url = f"{CORE_ROOT}/{competition}/events/"
        return DatasetManifest(
            manifest_id=stable_id("dataset", {"sport": "soccer", "competition": competition, "season": season, "dataset": dataset,
                                               "partition_key": partition_key, "sha256": checksum}),
            sport="soccer", competition=competition, partition_key=partition_key, dataset=dataset, season=season,
            source_url=source_url,
            sha256=checksum, row_count=frame.height, columns=frame.columns,
            package_version=importlib.metadata.version("sportsdataverse"),
            license="See ESPN data terms.",
            attribution="Match data provided by ESPN through SportsDataverse.",
            local_path=str(path.resolve()), file_size=stat.st_size, modified_ns=stat.st_mtime_ns,
            coverage=coverage, availability="partial" if incomplete else "available",
            availability_message=("Some source requests failed; retry to resume." if coverage.get("failed_requests")
                                  else "Some source records were unavailable; retry to resume.") if incomplete else None,
        )

    def player_game_log_manifest(self, competition: str, season: int, athlete_id: str) -> DatasetManifest:
        """Fetch only a selected player's season log; keep it in the local catalog."""
        if competition not in SOCCER_COMPETITIONS or not athlete_id.isdigit():
            raise ValueError("Expected a supported competition and numeric player ID")
        dataset = f"player_game_logs_{athlete_id}"
        path = self.data_dir / competition / str(season) / "player_game_logs" / f"{athlete_id}.parquet"
        if path.exists():
            frame = pl.read_parquet(path)
            return self.manifest_for(path, competition, season, dataset, frame)
        source_season = season if SOCCER_COMPETITIONS[competition][1] else season - 1
        from sports_analyst.analysis.research.state import ACTIVE_BUDGET, budget_json

        if ACTIVE_BUDGET.get() is not None:
            raw = budget_json(f"https://site.web.api.espn.com/apis/common/v3/sports/soccer/{competition}/athletes/{athlete_id}/gamelog?season={source_season}")
        else:
            SportsDataverseError = load_optional_module("sportsdataverse.errors", "Soccer player game logs").SportsDataverseError
            espn_soccer_player_gamelog = load_optional_module("sportsdataverse.soccer", "Soccer player game logs").espn_soccer_player_gamelog
            try:
                raw = espn_soccer_player_gamelog(league=competition, athlete_id=athlete_id, season=source_season,
                                               return_parsed=False, timeout=30, num_retries=2)
            except SportsDataverseError as error:
                raise OSError(str(error)) from error
        rows = []
        for season_type in raw.get("seasonTypes") or []:
            for category in season_type.get("categories") or []:
                names = category.get("names") or category.get("labels") or raw.get("names") or []
                for event in category.get("events") or []:
                    game_id = event.get("eventId") or event.get("id") or (event.get("event") or {}).get("id")
                    if not game_id:
                        continue
                    row = {"game_id": str(game_id), "date": event.get("date"), "athlete_id": athlete_id,
                           "season": season, "competition": competition}
                    for index, value in enumerate(event.get("stats") or []):
                        if index >= len(names):
                            continue
                        key = _stat_column(str(names[index]))
                        if key in {"goal_assists", "assists", "ast", "a"}:
                            row["assists"] = value
                    rows.append(row)
        if not rows:
            raise ValueError(f"No player game logs were returned for {athlete_id} in {season}")
        frame = _snapshot_order(pl.DataFrame(rows), dataset)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(path)
        return self.manifest_for(path, competition, season, dataset, frame)

    def player_expected_goals_manifest(self, competition: str, season: int, athlete_id: str,
                                       schedule: pl.DataFrame, lineups: pl.DataFrame,
                                       progress: Callable[[], None] | None = None) -> DatasetManifest:
        if competition not in SOCCER_COMPETITIONS or not athlete_id.isdigit():
            raise ValueError("Expected a supported competition and numeric player ID")
        required = {"game_id", "team_id", "athlete_id"}
        if not required <= set(lineups.columns):
            raise ValueError("Sync lineups before requesting player expected goals")
        final = schedule.filter(pl.col("status").cast(pl.String).str.to_lowercase().is_in(["status_final", "status_full_time", "final"]))
        games = final.get_column("event_id").cast(pl.String).to_list()
        appearances = lineups.filter((pl.col("athlete_id").cast(pl.String) == athlete_id)
                                     & pl.col("game_id").cast(pl.String).is_in(games))
        if appearances.is_empty():
            raise ValueError("No recorded player appearances for expected-goals analysis")
        # Successful match requests are cached individually; failed requests can
        # resume and newly synced appearances extend the player's season snapshot.
        frame = self.expected_goals.player_matches(competition, season, athlete_id, appearances, progress)
        frame = frame.with_columns(pl.lit(season).alias("season"), pl.lit(competition).alias("competition"))
        path = self.data_dir / competition / str(season) / "player_expected_goals" / f"{athlete_id}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(path)
        return self.manifest_for(path, competition, season, f"player_expected_goals_{athlete_id}", frame,
                                 expected_matches=appearances.get_column("game_id").n_unique())

    def season_statistics_manifest(self, competition: str, season: int, subject_type: str,
                                   subject_id: str, schedule: pl.DataFrame, lineups: pl.DataFrame,
                                   progress=None) -> DatasetManifest:
        if competition not in SOCCER_COMPETITIONS:
            raise ValueError("Select a supported soccer competition")
        if subject_type == "team":
            matches = schedule.filter((pl.col("home_team_id").cast(pl.String) == subject_id)
                                      | (pl.col("away_team_id").cast(pl.String) == subject_id))
        else:
            if not {"athlete_id", "game_id"} <= set(lineups.columns):
                raise ValueError("Sync player lineups before season statistics")
            games = lineups.filter(pl.col("athlete_id").cast(pl.String) == subject_id)["game_id"].cast(pl.String)
            matches = schedule.filter(pl.col("event_id").cast(pl.String).is_in(games.to_list()))
        matches = matches.filter(pl.col("status").cast(pl.String).str.to_lowercase().is_in(["status_final", "status_full_time", "final"]))
        stages = set(matches["competition_stage"].drop_nulls().to_list()) if "competition_stage" in matches.columns else set()
        source_season = season if SOCCER_COMPETITIONS[competition][1] else season - 1
        frame = self.season_statistics.fetch(competition, season, source_season, subject_type, subject_id, stages, progress)
        frame = frame.with_columns(pl.lit(season).alias("season"), pl.lit(competition).alias("competition"))
        path = self.data_dir / competition / str(season) / "season_statistics" / f"{subject_type}_{subject_id}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.write_parquet(path)
        manifest = self.manifest_for(path, competition, season, f"season_statistics_{subject_type}_{subject_id}", frame)
        return manifest.model_copy(update={"source_url": f"{CORE_ROOT}/{competition}/seasons/{source_season}/types/",
            "coverage": {f"{field}_rows": frame[field].is_not_null().sum() for field in FIELDS}})

    def load(self, manifest: DatasetManifest, columns=None, predicate: pl.Expr | None = None) -> pl.DataFrame:
        if manifest.sport != "soccer" or manifest.competition not in SOCCER_COMPETITIONS:
            raise ValueError("Expected a soccer manifest with a supported competition")
        return self._reader.load(manifest, columns, predicate)

    def clear_cache(self) -> None:
        self._reader.clear_cache()
