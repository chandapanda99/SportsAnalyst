"""Download standard: whole-league league tier, per-team detail only where the source is per game, cached reuse."""
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest
from fastapi.testclient import TestClient

from sports_analyst.api import create_app
from sports_analyst.application.service import AnalystApplication
from sports_analyst.config import Settings
from sports_analyst.datasets import download_scope
from sports_analyst.models import AggregateEvidence, AnalysisRequest, DatasetManifest


@pytest.mark.parametrize("sport", ["nfl", "nba"])
def test_season_file_sports_download_the_whole_league_and_reuse_cached_sources(tmp_path, monkeypatch, sport):
    app = AnalystApplication(Settings(_env_file=None, data_dir=tmp_path), analysis_runtime=False)
    connector = app.connectors[sport]
    with pytest.raises(Exception) as rejected:
        app.sync([2024], datasets=["play_by_play"], sport=sport, team_ids=["CHI"])
    assert "whole league" in str(rejected.value.__cause__)
    data = pl.DataFrame({"game_id": ["g1", "g2"], "play_id": [1, 2], "posteam": ["CHI", "DEN"]})
    calls = []

    def acquire(seasons, datasets, progress_callback=None, **kwargs):
        calls.append((seasons[0], datasets[0]))
        path = (app.settings.raw_dir if sport == "nfl" else connector.data_dir) / f"{datasets[0]}_{seasons[0]}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        data.write_parquet(path)
        return [connector.manifest_for(path, seasons[0], data, datasets[0])]

    monkeypatch.setattr(connector, "sync", acquire)
    # A file cached by an earlier team-scoped download is published as the whole-league snapshot, not fetched again.
    cached = acquire([2024], ["play_by_play"])[0]
    receipt = (app.settings.raw_dir if sport == "nfl" else connector.data_dir) / ".scoped-sources" / "2024" / "play_by_play.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(cached.model_dump_json(), encoding="utf-8")
    calls.clear()
    assert download_scope.adopt_cached_league_file(app, sport, 2024, "play_by_play").manifest_id == cached.manifest_id
    assert app.store.manifest_for_season(2024, "play_by_play", sport).partition_key is None
    assert calls == []


def test_groups_are_resolved_per_season_and_api_rejects_ambiguous_scope(tmp_path, monkeypatch):
    def catalog(sport, season, competition=None):
        return {"teams": [{"value": "CHI" if season == 2024 else "DEN", "label": "Recorded Team",
                            "conference_id": "group-x", "division_id": "division-x"}],
                "conferences": [{"value": "group-x", "label": "Recorded Conference"}], "divisions": []}

    monkeypatch.setattr(download_scope, "download_catalog", catalog)
    assert download_scope.resolve_download_teams("cfb", [2024, 2025], conference_id="group-x") == {2024: ["CHI"], 2025: ["DEN"]}
    assert download_scope.resolve_download_teams("soccer", [2024, 2025], "eng.1", division_id="division-x") == {
        2024: ["CHI"], 2025: ["DEN"]}
    with pytest.raises(ValueError, match="no verified members"):
        download_scope.resolve_download_teams("soccer", [2024], "eng.1", conference_id="unknown")
    with pytest.raises(ValueError, match="whole league"):
        download_scope.resolve_download_teams("nba", [2024], conference_id="group-x")
    app = AnalystApplication(Settings(_env_file=None, data_dir=tmp_path), analysis_runtime=False)
    client = TestClient(create_app(app))
    response = client.post("/api/datasets/soccer/sync", json={"seasons": [2024], "competition": "eng.1", "team_ids": ["10"],
                                                              "conference_id": "group-x"})
    assert response.status_code == 422
    assert client.post("/api/datasets/nfl/sync", json={"seasons": [2024], "team_ids": ["1"]}).status_code == 422
    assert client.get("/api/sports/soccer/download-catalog?season=2024&competition=eng.1").json()["teams"][0]["value"] == "CHI"
    calls = []

    def sync(seasons, key, datasets, sport, competition, **scope):
        calls.append(scope)
        app.events.emit(key, "complete", "Selected group ready", 1)

    monkeypatch.setattr(app, "sync", sync)
    response = client.post("/api/datasets/soccer/sync-stream", json={"seasons": [2024], "competition": "eng.1",
                                                                     "conference_id": "group-x"})
    assert response.status_code == 200 and "Selected group ready" in response.text
    assert calls == [{"conference_id": "group-x"}]


def test_soccer_team_sync_fetches_only_selected_teams_and_preserves_partition(tmp_path, monkeypatch):
    app = AnalystApplication(Settings(_env_file=None, data_dir=tmp_path), analysis_runtime=False)
    calls = []

    def acquire(seasons, datasets, **kwargs):
        team = kwargs.get("team_id")
        calls.append((team, datasets))
        data = pl.DataFrame({"event_id": ["match-1"], "home_team_id": [team or "10"], "away_team_id": ["20"]})
        path = tmp_path / "raw" / f"soccer-{team}.parquet"
        path.parent.mkdir(parents=True, exist_ok=True)
        data.write_parquet(path)
        item = app.connectors["soccer"].manifest_for(path, "eng.1", seasons[0], "play_by_play", data, 1, 1, 1,
                                                     f"team:{team}" if team else None)
        kwargs["manifest_callback"](item)
        return [item]

    monkeypatch.setattr(app.connectors["soccer"], "sync", acquire)
    items = app.sync([2024], datasets=["play_by_play", "lineups"], sport="soccer", competition="eng.1", team_ids=["10", "30"])
    # Fixtures for every club once, then match details for each selected club only.
    assert calls == [(None, ["play_by_play"]), ("10", ["play_by_play", "lineups"]), ("30", ["play_by_play", "lineups"])]
    assert {item.partition_key for item in items} == {None, "team:10", "team:30"}
    assert all(Path(item.local_path).exists() for item in items)


def test_team_scoped_analysis_does_not_publish_league_ranks_or_opponent_adjustments(pbp_pair):
    from sports_analyst.plugins.nfl import NFLPlugin

    manifests = {season: DatasetManifest(manifest_id=f"scoped-{season}", dataset="play_by_play", season=season,
        partition_key="team:KC", source_url="synthetic-test", sha256="a" * 64, row_count=frame.height,
        columns=frame.columns, package_version="test", local_path=f"C:/test/{season}.parquet")
        for season, frame in pbp_pair.items()}
    request = AnalysisRequest(question="Compare passing efficiency", scope={"team":"KC", "baseline_season":2024, "comparison_season":2025})
    result = NFLPlugin().analyze(request, pbp_pair, manifests)
    assert any(item.metric == "epa_per_dropback" for item in result.aggregate_evidence)
    assert not any("league_rank" in item.metric or "percentile" in item.metric or "opponent_adjusted" in item.metric
                   for item in result.aggregate_evidence)
    assert any("full-league data" in caveat for caveat in result.caveats)


def test_soccer_catalog_matches_app_season_and_does_not_invent_single_table_groups(monkeypatch):
    calls = []

    def standings(**kwargs):
        calls.append(kwargs)
        return {"season": {"year": 2024}, "children": [{"id": "1", "name": "Premier League",
            "standings": {"entries": [{"team": {"id": "10", "displayName": "Recorded Club"}}]}}]}

    monkeypatch.setattr(download_scope, "load_optional_module", lambda *args: SimpleNamespace(espn_soccer_standings=standings))
    catalog = download_scope._catalog("soccer", 2025, "eng.1", 0)
    assert calls[0]["season"] == 2024  # The app's 2024-25 season is ESPN season 2024.
    assert catalog["teams"][0]["value"] == "10"
    assert catalog["conferences"] == [] and catalog["divisions"] == []


def test_cfb_national_box_scores_rank_a_school_among_fbs_and_its_conference():
    from sports_analyst.plugins.cfb_league_box import box_league_evidence, team_game_table

    teams = [str(team) for team in range(1, 13)]
    games = [(f"{week}{home}", week, teams[home - 1], teams[home % 12]) for week in (1, 2, 3) for home in range(1, 13, 2)]
    schedule = pl.DataFrame({"game_id": [g[0] for g in games], "week": [g[1] for g in games], "season_type": ["regular"] * len(games),
                             "start_date": ["2025-09-06T19:00:00Z"] * len(games), "home_id": [g[2] for g in games],
                             "away_id": [g[3] for g in games], "home_division": ["fbs"] * len(games), "away_division": ["fbs"] * len(games),
                             "home_conference": ["A"] * len(games), "away_conference": ["A"] * len(games),
                             "home_points": [float(g[2]) * 3 for g in games], "away_points": [7.0] * len(games)})
    box = pl.DataFrame([{"game_id": g[0], "team_id": team, "totalYards": "300", "netPassingYards": "200", "rushingYards": "100",
                         "rushingAttempts": "30", "completionAttempts": "15/25", "turnovers": "1", "thirdDownEff": "5-12",
                         "fourthDownEff": "1-2"} for g in games for team in g[2:]])
    tables = {2024: team_game_table(schedule, box), 2025: team_game_table(schedule, box)}
    request = AnalysisRequest(sport="cfb", question="How did scoring change?", subject={"type": "team", "id": "11"},
                              scope={"team": "11", "baseline_season": 2024, "comparison_season": 2025})
    measured = [AggregateEvidence(evidence_id="points", metric="points_per_game", label="Points scored/game", value=0,
                                  baseline_value=0, comparison_value=0, unit="points", sample_size=3, row_set_sha256="0" * 64,
                                  dataset_manifest_ids=[], tool_execution_id="test")]
    rows = {item.metric: item for item in box_league_evidence(
        tables, {"baseline": request.scope.baseline, "comparison": request.scope.comparison}, request.scope.season_type, False,
        "11", measured, [], "test")}
    # School 11 is home every week and scores 33; every other home school scores less.
    assert rows["league_rank_points_per_game"].comparison_value == 1
    assert rows["conference_rank_points_per_game"].comparison_value == 1
    assert rows["league_rank_points_per_game"].context["league_teams"] == 12
