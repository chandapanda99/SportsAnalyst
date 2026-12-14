from __future__ import annotations

from pathlib import Path

import polars as pl
from fastapi.testclient import TestClient
from test_nba import _nba_frames

from sports_analyst.api import create_app
from sports_analyst.application.service import AnalystApplication
from sports_analyst.config import Settings
from sports_analyst.models import AnalysisRequest, AnalysisScope, AnalysisSubject, AnalysisWindow


def _game_frames(season: int, points: int) -> dict[str, pl.DataFrame]:
    frames = _nba_frames(season, points)
    pbp = frames["play_by_play"]
    game_id = pbp["game_id"][0]
    extra = pl.DataFrame({
        "game_id": [game_id] * 3,
        "sequence_number": [3, 4, 5],
        "text": ["LeBron James makes 2-foot layup", "Celtics Full timeout", "Austin Reaves misses 24-foot three point jumper"],
        "type_text": ["Layup Shot", "Full Timeout", "Jump Shot"],
        "period_number": [2, 2, 3],
        "clock_display_value": ["8:00", "7:40", "5:12"],
        "team_id": ["13", "2", "13"],
        "athlete_id_1": ["2544", None, "1641709"],
        "athlete_name_1": ["LeBron James", None, "Austin Reaves"],
        "home_score": [10, 10, 60],
        "away_score": [12, 12, 61],
        "score_value": [2, 0, 0],
        "scoring_play": [True, False, False],
        "shooting_play": [True, False, True],
        "coordinate_x_raw": [25.0, None, None],
        "coordinate_y_raw": [6.0, None, None],
    })
    constant = {column: pbp[column][0] for column in ("home_team_id", "away_team_id", "home_team_abbrev", "away_team_abbrev",
                                                      "home_team_name", "away_team_name", "game_date")}
    extra = extra.with_columns([pl.lit(value).alias(column) for column, value in constant.items()])
    frames["play_by_play"] = pl.concat([pbp, extra], how="diagonal_relaxed")
    team = frames["team_boxscores"]
    frames["team_boxscores"] = pl.concat([team, team.with_columns(
        pl.lit("13").alias("team_id"), pl.lit("LAL").alias("team_abbreviation"), pl.lit(points - 4).alias("team_score"),
        pl.lit(points).alias("opponent_team_score"), pl.lit(False).alias("team_winner"))], how="vertical_relaxed")
    players = frames["player_boxscores"]
    frames["player_boxscores"] = pl.concat([players, players.with_columns(
        pl.lit("2544").alias("player_id"), pl.lit("LeBron James").alias("player_name"), pl.lit("LAL").alias("team_abbreviation"),
        pl.lit(30).alias("points"), pl.lit(None, dtype=pl.Int64).alias("assists"))], how="diagonal_relaxed")
    return frames


def _application(tmp_path: Path) -> AnalystApplication:
    application = AnalystApplication(Settings(_env_file=None, data_dir=tmp_path, foundry_endpoint=""))
    connector = application.connectors["nba"]
    for season, points in ((2024, 105), (2025, 114)):
        for dataset, frame in _game_frames(season, points).items():
            source = tmp_path / f"{dataset}-{season}.parquet"
            frame.write_parquet(source)
            application.store.save_manifest(connector.register_local(source, season, dataset))
    return application


def _report(application: AnalystApplication):
    return application.investigate(AnalysisRequest(
        sport="nba", subject=AnalysisSubject(type="team", id="BOS"), question="How did Boston's scoring change?",
        scope=AnalysisScope(team="BOS", baseline=AnalysisWindow(season=2024, segment="regular_season"),
                            comparison=AnalysisWindow(season=2025, segment="regular_season"),
                            season_type="ALL", comparison_design="season_segments"),
        analysis_domain="offense", metrics=["points_per_game", "effective_fg_pct"]))


def test_nba_game_browser_returns_every_recorded_event_and_box_score(tmp_path: Path) -> None:
    application = _application(tmp_path)
    bundle = _report(application)
    client = TestClient(create_app(application))
    cited = next(play for play in bundle.play_evidence if play.season == 2025)
    response = client.post(f"/api/investigations/{bundle.run.investigation_id}/evidence/{cited.evidence_id}/plays")
    assert response.status_code == 200
    payload = response.json()
    plays = payload["plays"]
    assert [play["play_id"] for play in plays] == [1, 2, 3, 4, 5]
    assert {play["game_id"] for play in plays} == {cited.game_id}
    assert next(play for play in plays if play["play_id"] == cited.play_id) == cited.model_dump(mode="json")
    context = [play for play in plays if play["play_id"] != cited.play_id]
    assert all(play["evidence_role"] is None and play["window"] is None and play["metric_value"] is None for play in context)
    layup = next(play for play in plays if play["play_id"] == 3)
    assert layup["team"] == "LAL" and layup["visualization"]["shot_result"] == "Made"
    assert (layup["visualization"]["shot_x"], layup["visualization"]["shot_y"]) == (25.0, 6.0)
    timeout = next(play for play in plays if play["play_id"] == 4)
    assert timeout["visualization"]["event_type"] == "Full Timeout" and timeout["visualization"]["shot_x"] is None
    missed = next(play for play in plays if play["play_id"] == 5)
    # No coordinate was recorded, so none is invented.
    assert missed["visualization"]["shot_x"] is None and missed["visualization"]["shot_result"] == "Missed"
    # The recap timeline needs a recorded period, clock and score on every event; missing scores are not zeroed.
    assert all(play["visualization"]["period"] and play["visualization"]["clock"] for play in plays)
    assert [play["visualization"]["home_score"] - play["visualization"]["away_score"] for play in plays] == [3, 4, -2, -2, -1]
    assert "5 recorded game events" in payload["coverage"]
    box = payload["box_score"]
    assert [team["team"] for team in box["teams"]] == ["BOS", "LAL"]
    assert box["teams"][0]["points"] == 114 and box["teams"][1]["points"] == 110
    assert box["teams"][0]["steals"] is None
    lebron = next(player for player in box["players"] if player["name"] == "LeBron James")
    assert lebron["points"] == 30 and lebron["assists"] is None
    assert len(application.store.get_investigation(bundle.run.investigation_id).play_evidence) == len(bundle.play_evidence)


def test_nba_game_browser_falls_back_to_the_cited_event(tmp_path: Path, monkeypatch) -> None:
    application = _application(tmp_path)
    bundle = _report(application)
    client = TestClient(create_app(application))
    cited = bundle.play_evidence[0]

    def removed_snapshot(*args, **kwargs):
        raise FileNotFoundError("Removed snapshot")

    monkeypatch.setattr(application, "_load_dataset", removed_snapshot)
    response = client.post(f"/api/investigations/{bundle.run.investigation_id}/evidence/{cited.evidence_id}/plays")
    assert response.status_code == 200
    assert response.json()["retryable"] is True
    assert response.json()["plays"] == [cited.model_dump(mode="json")]
    assert response.json()["box_score"] is None
    assert client.post(f"/api/investigations/{bundle.run.investigation_id}/evidence/missing/plays").status_code == 404
