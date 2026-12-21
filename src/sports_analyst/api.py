from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from time import monotonic
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware

from sports_analyst import __version__
from sports_analyst.application.service import AnalystApplication
from sports_analyst.datasets.errors import safe_sync_message
from sports_analyst.datasets.soccer.catalog import SOCCER_COMPETITIONS
from sports_analyst.jobs.common import TERMINAL_STAGES, JobCancelled
from sports_analyst.model_settings import ModelSettingsError, ModelSettingsUpdate
from sports_analyst.models import (
    AnalysisOptions,
    AnalysisRequest,
    DatasetManifest,
    InvestigationBundle,
    InvestigationSummary,
    MetricDefinition,
    PlayerOption,
    RuntimeCapabilities,
    SportOption,
    ToolDefinition,
    stable_id,
)
from sports_analyst.plugins.basketball import BASKETBALL_SPORTS

logger = logging.getLogger("sports_analyst.api")


def bundled_frontend_directory() -> Path:
    """Resolve the production frontend in source and frozen desktop builds."""
    configured = os.getenv("SPORTS_ANALYST_FRONTEND_DIR")
    if configured:
        return Path(configured).expanduser().resolve()
    bundle_root = getattr(sys, "_MEIPASS", None)
    root = Path(bundle_root) if bundle_root else Path(__file__).resolve().parents[2]
    return root / "frontend" / "dist"


class SyncRequest(BaseModel):
    # NBA currently exposes 32 reviewed seasons and 31 bulk packages. Keep a
    # bounded payload without rejecting a valid full-catalog selection.
    seasons: list[int] = Field(min_length=1, max_length=64)
    datasets: list[str] | None = Field(default=None, min_length=1, max_length=64)
    competition: str | None = None
    team_ids: list[str] | None = Field(default=None, min_length=1, max_length=60)
    subdivision: str | None = None
    conference_id: str | None = None
    division_id: str | None = None


class FollowUpRequest(BaseModel):
    question: str = Field(min_length=3, max_length=2_000)


class ClearDatasetsRequest(BaseModel):
    competition: str | None = None
    confirmation: str


class EvidenceBatchRequest(BaseModel):
    evidence_ids: list[str] = Field(min_length=1, max_length=100)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"


def create_app(application: AnalystApplication | None = None, frontend_dir: Path | None = None) -> FastAPI:
    service = application or AnalystApplication(analysis_runtime=os.getenv("SPORTS_ANALYST_RUNTIME_ROLE") != "api")
    api = FastAPI(title="Open Sports Analyst", version=__version__)
    api.add_middleware(GZipMiddleware, minimum_size=1_000, compresslevel=5)
    catalog_lock = RLock()
    catalog_version = service.store.catalog_version()
    catalog_refreshed_at = monotonic()

    def enqueue(key: str, kind: str, payload: dict) -> None:
        from sports_analyst.jobs.cloud import ensure_dispatch
        from sports_analyst.jobs.common import QueueFull

        try:
            service.jobs.enqueue(key, kind, payload, service.settings.job_max_attempts,
                                 max_active=service.settings.max_active_jobs)
        except QueueFull as error:
            raise HTTPException(429, str(error), headers={"Retry-After": "30"}) from error
        except Exception as error:
            logger.error("job_enqueue_failed error_type=%s", type(error).__name__)
            raise HTTPException(503, "The job queue is unavailable. Please try again shortly.") from error
        ensure_dispatch(service.settings, service.jobs, key, kind)

    def job_status(key: str) -> dict:
        if service.jobs is not None:
            from sports_analyst.jobs.cloud import ensure_dispatch

            ensure_dispatch(service.settings, service.jobs, key)
            status = service.jobs.status(key)
            if status is None:
                raise HTTPException(404, "Job not found")
            if status.get("stage") == "complete" and service.settings.job_backend == "object":
                # Cloud workers publish to R2 outside this API replica.
                refresh_catalog()
            return status
        events = service.events.events(key)
        return events[-1] if events else {"stage": "pending", "message": "Waiting for progress", "progress": 0}

    def refresh_catalog() -> None:
        nonlocal catalog_version, catalog_refreshed_at
        if service.settings.job_backend == "object":
            with catalog_lock:
                version = service.jobs.catalog_version()
                legacy_refresh_due = version is None and monotonic() - catalog_refreshed_at > 60
                if version != catalog_version or legacy_refresh_due:
                    service.store._restore_durable_index()
                    catalog_version, catalog_refreshed_at = service.store.catalog_version(), monotonic()

    @api.get("/api/health")
    def health() -> dict[str, str]:
        """Report readiness after application construction has completed."""
        return {"status": "ready"}

    @api.get("/api/capabilities", response_model=RuntimeCapabilities)
    def capabilities() -> RuntimeCapabilities:
        return service.capabilities()

    @api.get("/api/model-settings")
    def model_settings() -> dict[str, Any]:
        """Current provider settings; secrets are reported only as set or not set."""
        return service.model_settings()

    @api.put("/api/model-settings")
    def update_model_settings(update: ModelSettingsUpdate, request: Request) -> dict[str, Any]:
        # A web page on another site must not be able to repoint the model, even on localhost.
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        loopback = {"localhost", "127.0.0.1", "::1"}
        same_site = origin is None or urlparse(origin).netloc == host or (
            # The development server proxies from another local port.
            urlparse(origin).hostname in loopback and urlparse(f"//{host}").hostname in loopback)
        if not same_site:
            raise HTTPException(403, "Model settings can only be changed from this app")
        if not request.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(415, "Send model settings as JSON")
        try:
            return service.update_model_settings(update)
        except PermissionError as error:
            raise HTTPException(403, str(error)) from error
        except ModelSettingsError as error:
            return {"ok": False, "error": str(error), "field": error.field, "settings": service.model_settings()}

    @api.delete("/api/datasets/{sport}")
    def clear_datasets(sport: str, request: ClearDatasetsRequest, x_data_admin_token: str | None = Header(default=None)) -> dict:
        token = service.settings.data_admin_token.get_secret_value() if service.settings.data_admin_token else ""
        if service.store.persistence.durable and not token:
            raise HTTPException(403, "Cloud data deletion requires SPORTS_ANALYST_DATA_ADMIN_TOKEN to be configured")
        if token and not secrets.compare_digest(token, x_data_admin_token or ""):
            raise HTTPException(403, "A valid data administrator token is required")
        if request.confirmation != "CLEAR DOWNLOADED DATA":
            raise HTTPException(422, "Explicit deletion confirmation is required")
        if service.jobs is not None:
            if hasattr(service.jobs, "has_active_work"):
                active_work = service.jobs.has_active_work()
            else:
                record = service.jobs._read_json("jobs/active.json") or {}
                active_work = any((service.jobs.status(key) or {}).get("stage") not in TERMINAL_STAGES
                                  for key in record.get("jobs", []))
            if active_work:
                raise HTTPException(409, "Wait for queued or running jobs to finish before clearing data")
        elif service.events.has_active_work():
            raise HTTPException(409, "Wait for running jobs to finish before clearing data")
        try:
            count = service.store.clear_datasets(sport, request.competition)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        service.clear_caches()
        refresh_catalog()
        return {"deleted_packages": count}

    @api.get("/api/data-sources")
    def data_sources(sport: str | None = None):
        from sports_analyst.datasets.providers import CAPABILITIES

        if sport is not None and sport not in {"nfl", "nba", "cfb", "soccer", "mbb", "wbb"}:
            raise HTTPException(status_code=400, detail="Unsupported sport")
        sources = [item.model_dump(mode="json") for item in CAPABILITIES if sport is None or item.sport == sport]
        for item in sources:
            if item["sport"] == "cfb" and item["provider_id"] in {"ncaa", "cfbd"}:
                enabled = getattr(service.settings, f"cfb_{item['provider_id']}_enabled")
                item.update(automatic=enabled, usage_confirmation_required=True,
                            usage_confirmed=service.settings.cfb_secondary_usage_confirmed,
                            modeled_values_policy="Current-model recomputation only; legacy secondary EPA/WPA are retained, not merged")
                from sports_analyst.datasets.cfb_policy import FEATURES, POLICY_VERSION, PROVIDER_FIELDS

                item.update(enabled=enabled, automatic=enabled and bool(PROVIDER_FIELDS[item["provider_id"]]),
                            feature_policy_version=POLICY_VERSION, feature_policies=FEATURES,
                            verified_rendering_fields=sorted(PROVIDER_FIELDS[item["provider_id"]]))
        return sources

    @api.get("/api/datasets", response_model=list[DatasetManifest])
    def datasets(sport: str | None = None, provider_id: str = "primary", processing_version: str = "1",
                 include_providers: bool = False) -> list[DatasetManifest]:
        refresh_catalog()
        return service.store.manifests(sport=sport, provider_id=None if include_providers else provider_id,
                                       processing_version=None if include_providers else processing_version)

    @api.get("/api/sports", response_model=list[SportOption])
    def sports() -> list[SportOption]:
        return service.sport_options()

    @api.get("/api/sports/{sport}/options", response_model=AnalysisOptions)
    def analysis_options(sport: str, competition: str | None = None) -> AnalysisOptions:
        refresh_catalog()
        try:
            return service.analysis_options(sport, competition)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except Exception as error:
            logger.exception("analysis_options_unavailable sport=%s competition=%s", sport, competition)
            raise HTTPException(503, "Sport discovery could not load. Retry or check worker logs.") from error


    @api.get("/api/sports/cfb/catalog")
    def cfb_catalog(season: int | None = Query(None, ge=1999, le=2100), subdivision: str | None = None,
                    conference_id: str | None = None):
        try:
            return service.connectors["cfb"].catalog(season, subdivision, conference_id)
        except Exception as error:
            logger.exception("cfb_catalog_unavailable season=%s subdivision=%s", season, subdivision)
            raise HTTPException(503, "College-football catalog could not load. Retry or check worker logs.") from error

    @api.get("/api/sports/{sport}/catalog")
    def college_basketball_catalog(sport: Literal["mbb", "wbb"], season: int | None = Query(None, ge=2002, le=2100)):
        """Division I schools grouped by conference for one season; fetches that season's small conference files if needed."""
        try:
            return service.college_basketball_catalog(sport, season)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except Exception as error:
            logger.exception("college_basketball_catalog_unavailable season=%s", season)
            raise HTTPException(503, "The college basketball school list could not load. Retry or check worker logs.") from error

    @api.get("/api/sports/cfb/players/{athlete_id}/seasons")
    def cfb_player_seasons(athlete_id: str):
        try:
            return {"seasons": service.connectors["cfb"].player_seasons(athlete_id)}
        except Exception as error:
            logger.exception("cfb_player_history_unavailable athlete_id=%s", athlete_id)
            raise HTTPException(503, "Player season/transfer history could not be verified. Retry before investigating.") from error

    @api.get("/api/sports/{sport}/download-catalog")
    def download_scope_catalog(sport: str, season: int = Query(..., ge=1920, le=2100), competition: str | None = None):
        from sports_analyst.datasets.download_scope import download_catalog

        try:
            return download_catalog(sport, season, competition)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except Exception as error:
            raise HTTPException(503, "Download groups could not load. Retry or use a team or full-league download.") from error

    def validate_sync_scope(sport, request):
        from sports_analyst.datasets.download_scope import resolve_download_teams

        try:
            teams = resolve_download_teams(sport, request.seasons, request.competition, request.team_ids,
                                           request.conference_id, request.division_id)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except Exception as error:
            raise HTTPException(503, "Season-specific download groups could not be verified. Retry before downloading.") from error
        if sport != "cfb":
            return
        from sports_analyst.datasets.cfb import CFB_BASE_DATASETS
        from sports_analyst.datasets.cfb_league_files import LEAGUE_DATASETS
        from sports_analyst.datasets.tiers import tiers

        # A conference resolves to its schools for every selected season; the sync itself takes school IDs.
        request.team_ids = sorted({team for season_teams in (teams or {}).values() for team in season_teams}) or None
        request.conference_id = request.division_id = None
        _, detail = tiers("cfb").split(request.datasets or [*LEAGUE_DATASETS, *CFB_BASE_DATASETS])
        if detail and (not request.team_ids or len(request.team_ids) * len(set(request.seasons)) > 200):
            raise HTTPException(422, "Choose schools or a conference for college-football game details; a download may "
                                     "contain at most 200 school-season selections.")

    @api.get("/api/sports/{sport}/metrics/{metric}", response_model=MetricDefinition)
    def metric_definition(sport: str, metric: str) -> MetricDefinition:
        try:
            return service.explain_metric(metric, sport)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.get("/api/sports/{sport}/tools", response_model=list[ToolDefinition])
    def tools(sport: str) -> list[ToolDefinition]:
        try:
            return service.tool_definitions(sport)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.get("/api/sports/{sport}/players", response_model=list[PlayerOption])
    def players(sport: str, query: str = "", competition: str | None = None,
                team_id: str | None = None, season: int | None = None,
                subdivision: str | None = None, conference_id: str | None = None) -> list[PlayerOption]:
        refresh_catalog()
        try:
            return service.resolve_players(query, sport, competition,
                                           **({"team_id": team_id, "season": season} if sport == "cfb" else {}))
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except Exception as error:
            logger.exception("player_search_unavailable sport=%s", sport)
            raise HTTPException(503, "Player roster could not load. Retry or check worker logs.") from error

    @api.post("/api/datasets/{sport}/sync", status_code=202)
    def sync_datasets(sport: str, request: SyncRequest, background_tasks: BackgroundTasks) -> dict[str, str | int]:
        validate_sync_scope(sport, request)
        try:
            service._sport(sport)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        if sport == "soccer" and request.competition not in SOCCER_COMPETITIONS:
            raise HTTPException(status_code=422, detail="Select a supported soccer competition")
        job_id = stable_id(
            "sync",
            {"sport": sport, "competition": request.competition, "seasons": sorted(request.seasons),
             "datasets": request.datasets, "time": datetime.now(UTC).isoformat()},
        )
        timeout_seconds = service.dataset_sync_timeout_seconds(request.seasons, request.datasets, sport)

        if service.jobs is not None:
            enqueue(job_id, "sync", {**request.model_dump(mode="json"), "sport": sport})
            return {"job_id": job_id, "timeout_seconds": timeout_seconds}

        def execute() -> None:
            try:
                service.sync(request.seasons, job_id, request.datasets, sport, request.competition,
                             **{name: getattr(request, name) for name in ("team_ids", "conference_id", "division_id")
                                if getattr(request, name) and (sport != "cfb" or name == "team_ids")})
            except Exception as error:
                logger.error("dataset_sync_failed job_id=%s error_type=%s", job_id, type(error).__name__)
                logger.debug("dataset_sync_failed_details job_id=%s", job_id, exc_info=True)
                service.events.emit(job_id, "failed", safe_sync_message(error), 1.0, **getattr(error, "context", {}))

        background_tasks.add_task(execute)
        return {"job_id": job_id, "timeout_seconds": timeout_seconds}

    @api.post("/api/datasets/{sport}/sync-stream")
    async def sync_datasets_stream(sport: str, request: SyncRequest) -> StreamingResponse:
        """Keep cloud dataset work and progress on one request and one application instance."""
        await asyncio.to_thread(validate_sync_scope, sport, request)
        try:
            service._sport(sport)
        except ValueError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        if sport == "soccer" and request.competition not in SOCCER_COMPETITIONS:
            raise HTTPException(status_code=422, detail="Select a supported soccer competition")
        job_id = stable_id(
            "sync",
            {"sport": sport, "competition": request.competition, "seasons": sorted(request.seasons),
             "datasets": request.datasets, "time": datetime.now(UTC).isoformat()},
        )
        timeout_seconds = service.dataset_sync_timeout_seconds(request.seasons, request.datasets, sport)
        if service.jobs is not None:
            await asyncio.to_thread(enqueue, job_id, "sync", {**request.model_dump(mode="json"), "sport": sport})
            return StreamingResponse(
                _event_stream(service, job_id, timeout_seconds=timeout_seconds), media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Job-ID": job_id,
                         "X-Job-Timeout-Seconds": str(timeout_seconds)},
            )
        return StreamingResponse(
            _dataset_sync_stream(service, job_id, sport, request.seasons, request.datasets, timeout_seconds, request.competition,
                                 request.team_ids, request.conference_id, request.division_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.get("/api/dataset-jobs/{job_id}/events")
    async def dataset_events(
            job_id: str, timeout_seconds: int | None = Query(default=None, ge=30, le=3_600),
            after: int = Query(default=0, ge=0), last_event_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        return StreamingResponse(
            _event_stream(service, job_id, timeout_seconds=timeout_seconds, after=_cursor(after, last_event_id)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.get("/api/dataset-jobs/{job_id}/status")
    def dataset_job_status(job_id: str) -> dict:
        return job_status(job_id)

    @api.post("/api/investigations", status_code=202)
    def create_investigation(request: AnalysisRequest, background_tasks: BackgroundTasks) -> dict[str, str]:
        investigation_id = stable_id("investigation", {"request": request.model_dump(), "time": datetime.now(UTC).isoformat()})
        if service.jobs is not None:
            enqueue(investigation_id, "investigation", request.model_dump(mode="json"))
            return {"investigation_id": investigation_id}

        def execute() -> None:
            try:
                service.investigate(request, investigation_id)
            except JobCancelled:
                logger.info("investigation_cancelled investigation_id=%s", investigation_id)
            except Exception as error:
                logger.error("investigation_failed investigation_id=%s error_type=%s", investigation_id, type(error).__name__)
                logger.debug("investigation_failed_details investigation_id=%s", investigation_id, exc_info=True)
                service.events.emit(investigation_id, "failed", str(error), 1.0)

        background_tasks.add_task(execute)
        return {"investigation_id": investigation_id}

    @api.post("/api/investigations/stream")
    async def create_investigation_stream(request: AnalysisRequest) -> StreamingResponse:
        """Run an investigation on the instance serving its progress stream."""
        investigation_id = stable_id("investigation", {"request": request.model_dump(), "time": datetime.now(UTC).isoformat()})
        if service.jobs is not None:
            await asyncio.to_thread(enqueue, investigation_id, "investigation", request.model_dump(mode="json"))
            return StreamingResponse(
                _event_stream(service, investigation_id, timeout_seconds=3600), media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Investigation-ID": investigation_id},
            )

        def execute() -> None:
            service.investigate(request, investigation_id)

        return StreamingResponse(
            _investigation_work_stream(service, investigation_id, execute, "investigation"),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Investigation-ID": investigation_id,
            },
        )

    @api.get("/api/investigations", response_model=list[InvestigationSummary])
    def investigations(
            limit: int | None = Query(default=None, ge=1, le=500),
            offset: int = Query(default=0, ge=0),
            sport: str | None = Query(default=None),
    ) -> list[InvestigationSummary]:
        page_size = limit or service.settings.investigation_history_limit
        refresh_catalog()
        return service.store.list_investigation_summaries(page_size, offset, sport)

    @api.get("/api/investigations/{investigation_id}", response_model=InvestigationBundle)
    def investigation(investigation_id: str) -> InvestigationBundle:
        try:
            from sports_analyst.analysis.research.presentation import refresh_chart_presentation

            return refresh_chart_presentation(service.store.get_investigation(investigation_id), store=service.store)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.get("/api/investigations/{investigation_id}/thread", response_model=list[InvestigationBundle])
    def investigation_thread(investigation_id: str) -> list[InvestigationBundle]:
        try:
            from sports_analyst.analysis.research.presentation import refresh_chart_presentation

            return [refresh_chart_presentation(bundle, store=service.store) for bundle in service.store.investigation_thread(investigation_id)]
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.delete("/api/investigations/{investigation_id}", status_code=204)
    def delete_investigation(investigation_id: str) -> Response:
        try:
            service.store.delete_investigation(investigation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except RuntimeError as error:
            logger.error("investigation_delete_rejected investigation_id=%s", investigation_id)
            raise HTTPException(status_code=500, detail=str(error)) from error
        logger.info("investigation_deleted investigation_id=%s", investigation_id)
        return Response(status_code=204)

    @api.get("/api/investigations/{investigation_id}/events")
    async def investigation_events(
            investigation_id: str, after: int = Query(default=0, ge=0), last_event_id: str | None = Header(default=None)
    ) -> StreamingResponse:
        return StreamingResponse(
            _event_stream(service, investigation_id, after=_cursor(after, last_event_id)),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @api.get("/api/investigations/{investigation_id}/status")
    def investigation_status(investigation_id: str) -> dict[str, Any]:
        return job_status(investigation_id)

    @api.post("/api/investigations/{investigation_id}/cancel")
    def cancel_investigation(investigation_id: str) -> dict[str, bool]:
        """Stop an analysis; False means it had already finished."""
        return {"cancelled": (service.jobs or service.events).cancel(investigation_id)}

    @api.post("/api/investigations/{investigation_id}/follow-ups", status_code=202)
    def follow_up(investigation_id: str, request: FollowUpRequest, background_tasks: BackgroundTasks) -> dict[str, str]:
        try:
            service.store.get_investigation(investigation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        child_id = stable_id(
            "investigation",
            {"parent": investigation_id, "question": request.question, "time": datetime.now(UTC).isoformat()},
        )
        if service.jobs is not None:
            enqueue(child_id, "follow_up", {"parent_id": investigation_id, "question": request.question})
            return {"investigation_id": child_id}

        def execute() -> None:
            try:
                service.follow_up(investigation_id, request.question, child_id)
            except JobCancelled:
                logger.info("follow_up_cancelled investigation_id=%s", child_id)
            except Exception as error:
                logger.error("follow_up_failed investigation_id=%s error_type=%s", child_id, type(error).__name__)
                logger.debug("follow_up_failed_details investigation_id=%s", child_id, exc_info=True)
                service.events.emit(child_id, "failed", str(error), 1.0)

        background_tasks.add_task(execute)
        return {"investigation_id": child_id}

    @api.post("/api/investigations/{investigation_id}/follow-ups/stream")
    async def follow_up_stream(investigation_id: str, request: FollowUpRequest) -> StreamingResponse:
        """Run a follow-up on the instance serving its progress stream."""
        try:
            service.store.get_investigation(investigation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        child_id = stable_id(
            "investigation",
            {"parent": investigation_id, "question": request.question, "time": datetime.now(UTC).isoformat()},
        )
        if service.jobs is not None:
            await asyncio.to_thread(enqueue, child_id, "follow_up", {"parent_id": investigation_id, "question": request.question})
            return StreamingResponse(
                _event_stream(service, child_id, timeout_seconds=3600), media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Investigation-ID": child_id},
            )

        def execute() -> None:
            service.follow_up(investigation_id, request.question, child_id)

        return StreamingResponse(
            _investigation_work_stream(service, child_id, execute, "follow_up"),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Investigation-ID": child_id,
            },
        )

    @api.get("/api/investigations/{investigation_id}/evidence/{evidence_id}")
    def evidence(investigation_id: str, evidence_id: str) -> Any:
        try:
            return service.evidence(investigation_id, evidence_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.post("/api/investigations/{investigation_id}/evidence/batch")
    def evidence_batch(investigation_id: str, request: EvidenceBatchRequest) -> list[Any]:
        try:
            return service.evidence_many(investigation_id, request.evidence_ids)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @api.post("/api/investigations/{investigation_id}/evidence/{evidence_id}/plays")
    def cfb_game_plays(investigation_id: str, evidence_id: str):
        try:
            item = service.evidence(investigation_id, evidence_id)
            if getattr(item, "sport", None) == "nfl":
                from sports_analyst.application.nfl_game import game_plays
                return game_plays(service, investigation_id, evidence_id)
            if getattr(item, "sport", None) in BASKETBALL_SPORTS:
                from sports_analyst.application.nba_game import game_plays as nba_game_plays
                return nba_game_plays(service, investigation_id, evidence_id)
            if getattr(item, "sport", None) != "cfb":
                raise HTTPException(422, "Recorded NFL, NBA or college-football play evidence is required")
            context = item.visualization.cfb_statistics if item.visualization else None
            from sports_analyst.datasets.cfb_rendering import RENDER_FIELDS, RENDER_VERSION, with_render_context
            from sports_analyst.datasets.cfb_identity import needs_identity_refresh

            modeled = (context or {}).get("modeled_plays") or []
            if modeled and all("participants" in row for row in modeled):
                first = modeled[0]
                rows = [{**row, "id": row["play_id"]} for row in modeled]
                refreshed = {}
                from sports_analyst.datasets.cfb_policy import acquisition_plan

                enabled = [name for name in ("ncaa", "cfbd") if getattr(service.settings, f"cfb_{name}_enabled")]
                needs_context = bool(acquisition_plan(rows, "rendering", enabled)["providers"])
                if needs_context or needs_identity_refresh(rows) or any((row.get("render_context_version") or 0) < RENDER_VERSION for row in rows):
                    try:
                        refreshed = service.connectors["cfb"].game_plays(item.game_id, item.season)
                        by_id = {row["id"]: row for row in refreshed["plays"]}
                        rows = [with_render_context(row, by_id.get(row["id"], {})) for row in rows]
                    except Exception:
                        logger.warning("cfb_saved_render_context_unavailable game_id=%s", item.game_id)
                if not refreshed:
                    try:
                        refreshed = {"game_roster": service.connectors["cfb"].game_roster(item.game_id, item.season)}
                    except Exception:
                        logger.warning("cfb_game_roster_unavailable game_id=%s", item.game_id)
                return {"plays": rows,
                        "game_roster": refreshed.get("game_roster", []),
                        "teams": (context or {}).get("teams") or refreshed.get("teams", []),
                        "coverage": f"{len(modeled)}/{first['source_play_count']} source plays processed; modeled EPA and spread-free WPA",
                        "message": f"SportsDataverse {first['provider_version']}; athlete IDs from structured ESPN participants only"}
            selected = (context or {}).get("selected_play")
            try:
                detail = service.connectors["cfb"].game_plays(item.game_id, item.season)
            except Exception:
                if not selected:
                    raise
                return {"plays": [selected], "teams": (context or {}).get("teams") or [],
                        "coverage": "Saved selected-play evidence; the remaining game could not load",
                        "message": "Saved evidence is preserved. Full-game browsing requires a source retry."}
            if selected:
                detail["plays"] = [with_render_context(selected, row) if row["id"] == selected["id"] else row for row in detail["plays"]]
                if not any(row["id"] == selected["id"] for row in detail["plays"]):
                    detail["plays"].append(selected)
            if modeled:
                by_id = {row["play_id"]: row for row in modeled}
                for row in detail["plays"]:
                    saved = by_id.get(row["id"], {})
                    refreshed = with_render_context(saved, row)
                    row.update({field: refreshed[field] for field in RENDER_FIELDS if refreshed.get(field) is not None})
                    row.update({field: saved[field] for field in ("epa", "wpa", "cpoe", "cp", "xpass", "pass_oe")
                                if saved.get(field) is not None})
                detail["coverage"] += f"; {len(modeled)} plays have saved modeled values"
            return detail
        except KeyError as error:
            raise HTTPException(404, "Game evidence was not found") from error
        except HTTPException:
            raise
        except Exception as error:
            logger.exception("game_plays_unavailable investigation_id=%s", investigation_id)
            raise HTTPException(503, "Recorded play detail could not load. Retry or check worker logs.") from error

    @api.get("/api/investigations/{investigation_id}/export")
    def export(investigation_id: str, export_format: str = "html") -> FileResponse:
        if export_format not in {"html", "markdown"}:
            raise HTTPException(status_code=400, detail="format must be html or markdown")
        try:
            path = service.store.export_path(investigation_id, export_format)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        is_html = export_format == "html"
        filename = f"{investigation_id}_analysis_report.html" if is_html else f"{investigation_id}_analysis_report.md"
        media_type = "text/html; charset=utf-8" if is_html else "text/markdown; charset=utf-8"
        return FileResponse(path, media_type=media_type, filename=filename)

    frontend = frontend_dir or bundled_frontend_directory()
    if frontend.exists():
        api.frontend("/", directory=str(frontend))
    return api


def _cursor(after: int, last_event_id: str | None) -> int:
    try:
        return max(after, int(last_event_id or 0), 0)
    except ValueError:
        raise HTTPException(400, "Last-Event-ID must be an integer") from None


async def _event_stream(
        service: AnalystApplication,
        key: str,
        timeout_seconds: float | None = None,
        poll_interval: float = 0.1,
        heartbeat_interval: float = 15.0,
        after: int = 0,
):
    loop = asyncio.get_running_loop()
    timeout = timeout_seconds if timeout_seconds is not None else service.settings.event_stream_timeout_seconds
    deadline = loop.time() + timeout
    next_heartbeat = loop.time() + heartbeat_interval
    while loop.time() < deadline:
        if service.jobs is not None:
            try:
                events = await asyncio.to_thread(service.jobs.events, key, after)
                for event in events:
                    after = event["sequence"]
                    yield f"id: {after}\n" + _sse(event)
                    if event["stage"] in TERMINAL_STAGES:
                        return
                if events:
                    deadline = loop.time() + timeout
                if not events:
                    status = await asyncio.to_thread(service.jobs.status, key)
                    if status and status.get("stage") in TERMINAL_STAGES:
                        yield _sse(status)
                        return
            except Exception as error:
                logger.warning("job_progress_unavailable key=%s error_type=%s", key, type(error).__name__)
            if loop.time() >= next_heartbeat:
                yield ": keep-alive\n\n"
                next_heartbeat = loop.time() + heartbeat_interval
            await asyncio.sleep(max(2, poll_interval))
            continue
        events = service.events.events(key, after)
        for event in events:
            after = int(event["sequence"])
            yield f"id: {after}\n" + _sse(event)
            deadline = loop.time() + timeout
            if event["stage"] in TERMINAL_STAGES:
                return
        if loop.time() >= next_heartbeat:
            yield ": keep-alive\n\n"
            next_heartbeat = loop.time() + heartbeat_interval
        await asyncio.sleep(poll_interval)
    logger.info("event_stream_inactivity_timeout key=%s timeout_seconds=%s", key, timeout)
    yield _sse(
        {
            "stage": "timeout",
            "message": "Live progress timed out; checking for a completed result",
            "progress": 0.95,
        }
    )


async def _dataset_sync_stream(
        service: AnalystApplication,
        job_id: str,
        sport: str,
        seasons: list[int],
        datasets: list[str] | None,
        timeout_seconds: float,
        competition: str | None = None,
        team_ids: list[str] | None = None,
        conference_id: str | None = None,
        division_id: str | None = None,
):
    """Run a blocking dataset sync while its SSE response keeps the hosting instance active."""

    def execute() -> None:
        try:
            scope = {"team_ids": team_ids, "conference_id": conference_id, "division_id": division_id}
            service.sync(seasons, job_id, datasets, sport, competition,
                         **{name: value for name, value in scope.items() if value and (sport != "cfb" or name == "team_ids")})
        except Exception as error:
            logger.error("dataset_sync_failed job_id=%s error_type=%s", job_id, type(error).__name__)
            logger.debug("dataset_sync_failed_details job_id=%s", job_id, exc_info=True)
            service.events.emit(job_id, "failed", safe_sync_message(error), 1.0, **getattr(error, "context", {}))

    task = asyncio.create_task(asyncio.to_thread(execute))
    try:
        async for event in _event_stream(service, job_id, timeout_seconds=timeout_seconds):
            yield event
    finally:
        if task.done():
            await task


async def _investigation_work_stream(service: AnalystApplication, investigation_id: str, execute: Callable[[], None], operation: str):
    """Keep model work attached to the same cloud request as its SSE progress."""

    def execute_safely() -> None:
        try:
            execute()
        except JobCancelled:
            logger.info("%s_cancelled investigation_id=%s", operation, investigation_id)
        except Exception as error:
            logger.error(
                "%s_failed investigation_id=%s error_type=%s",
                operation,
                investigation_id,
                type(error).__name__,
            )
            logger.debug("%s_failed_details investigation_id=%s", operation, investigation_id, exc_info=True)
            service.events.emit(investigation_id, "failed", str(error), 1.0)

    task = asyncio.create_task(asyncio.to_thread(execute_safely))
    try:
        async for event in _event_stream(service, investigation_id, timeout_seconds=3_600):
            yield event
    finally:
        if task.done():
            await task


app = create_app()
