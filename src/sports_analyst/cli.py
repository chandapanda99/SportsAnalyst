from __future__ import annotations

import json
from typing import Annotated

import typer

from sports_analyst.application.service import AnalystApplication
from sports_analyst.config import get_settings
from sports_analyst.datasets.soccer.catalog import SOCCER_COMPETITIONS
from sports_analyst.models import AnalysisRequest, AnalysisScope

app = typer.Typer(help="Open Sports Analyst — evidence-bound local sports analysis")
data_app = typer.Typer(help="Manage local sports datasets")
investigate_app = typer.Typer(help="Inspect and export investigations")
providers_app = typer.Typer(help="Inspect model providers")
eval_app = typer.Typer(help="Run the deterministic evaluation suite")
app.add_typer(data_app, name="data")
app.add_typer(investigate_app, name="investigate")
app.add_typer(providers_app, name="providers")
app.add_typer(eval_app, name="eval")


@data_app.command("sync")
def data_sync(
    sport: Annotated[str, typer.Argument()] = "nfl",
    season: Annotated[list[int] | None, typer.Option("--season")] = None,
    dataset: Annotated[list[str] | None, typer.Option("--dataset")] = None,
    competition: Annotated[str | None, typer.Option("--competition", help="Soccer competition code, e.g. eng.1 or usa.1")] = None,
    team: Annotated[list[str] | None, typer.Option("--team", help="Selected ESPN college-football school IDs")] = None,
) -> None:
    sport = sport.lower()
    if sport not in {"nfl", "nba", "soccer", "cfb", "mbb", "wbb"}:
        raise typer.BadParameter("sport must be nfl, nba, soccer, cfb, mbb, or wbb")
    if sport == "cfb" and not team:
        raise typer.BadParameter("college football requires at least one --team ESPN school ID")
    if sport == "soccer" and competition not in SOCCER_COMPETITIONS:
        raise typer.BadParameter("soccer requires --competition with a supported league code")
    if not season:
        raise typer.BadParameter("provide at least one --season")
    manifests = AnalystApplication().sync(season, datasets=dataset, sport=sport, competition=competition,
                                         **({"team_ids": team} if sport == "cfb" else {}))
    for manifest in manifests:
        typer.echo(f"{manifest.sport} {manifest.season} {manifest.dataset}: {manifest.row_count:,} rows · {manifest.manifest_id}")


@data_app.command("list")
def data_list(sport: str | None = typer.Option(None, help="Filter by nfl, nba, soccer, cfb, mbb, or wbb"),
              competition: str | None = typer.Option(None, help="Filter soccer datasets by competition code")) -> None:
    if sport and sport.lower() not in {"nfl", "nba", "soccer", "cfb", "mbb", "wbb"}:
        raise typer.BadParameter("sport must be nfl, nba, soccer, cfb, mbb, or wbb")
    if competition and competition not in SOCCER_COMPETITIONS:
        raise typer.BadParameter("unsupported soccer competition")
    for manifest in AnalystApplication().store.manifests(sport=sport.lower() if sport else None, competition=competition):
        season = "shared" if manifest.season == 0 else str(manifest.season)
        typer.echo(f"{manifest.sport:<6} {manifest.competition or '-':<9} {season:>6}  {manifest.dataset:<22}  {manifest.row_count:>7,} rows  {manifest.sha256[:12]}")


@app.command("ask")
def ask(
    question: str,
    compare: str = typer.Option(..., help="Baseline and comparison seasons, for example 2024:2025"),
    team: str = typer.Option(..., help="NFL team abbreviation or city/name"),
    season_type: str = typer.Option("REG"),
    domain: str = typer.Option("passing", help="Analysis domain: passing, rushing, or offense"),
) -> None:
    try:
        baseline, comparison = (int(item) for item in compare.split(":", 1))
    except ValueError as error:
        raise typer.BadParameter("--compare must look like 2024:2025") from error
    request = AnalysisRequest(
        question=question,
        analysis_domain=domain.lower(),
        scope=AnalysisScope(
            team=team,
            baseline_season=baseline,
            comparison_season=comparison,
            season_type=season_type.upper(),
            comparison_design="full_seasons",
        ),
    )
    bundle = AnalystApplication().investigate(request)
    typer.echo(f"{bundle.run.investigation_id}\n{bundle.summary}")


@investigate_app.command("show")
def investigate_show(investigation_id: str) -> None:
    bundle = AnalystApplication().store.get_investigation(investigation_id)
    typer.echo(bundle.model_dump_json(indent=2))


@investigate_app.command("export")
def investigate_export(investigation_id: str, format: str = typer.Option("html")) -> None:
    typer.echo(AnalystApplication().store.export_path(investigation_id, format))


@providers_app.command("check")
def providers_check() -> None:
    typer.echo(AnalystApplication().capabilities().model_dump_json(indent=2))


@app.command("capabilities")
def capabilities() -> None:
    typer.echo(AnalystApplication().capabilities().model_dump_json(indent=2))


@eval_app.command("run")
def eval_run() -> None:
    from sports_analyst.analysis.evaluation import evaluation_cases

    typer.echo(json.dumps({"cases": len(evaluation_cases()), "status": "definitions-valid"}, indent=2))


@app.command("serve")
def serve(host: str = "127.0.0.1", port: int = 8767) -> None:
    import uvicorn

    uvicorn.run(
        "sports_analyst.api:app",
        host=host,
        port=port,
        reload=False,
        log_level=get_settings().log_level,
    )
