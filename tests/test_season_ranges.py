"""Season-range reports measure every season between the endpoints, in every sport that offers them."""

from __future__ import annotations

import polars as pl
import pytest

from sports_analyst.models import AnalysisRequest, DatasetManifest
from sports_analyst.plugins.cfb import CFBPlugin

SEASONS = (2022, 2023, 2024)


def _manifest(season):
    return DatasetManifest(manifest_id=f"schedules-{season}", sport="cfb", dataset="schedules", season=season, source_url="local",
                           sha256="0" * 64, row_count=1, columns=[], package_version="test", license="test", attribution="test",
                           local_path="local", file_size=1, modified_ns=1)


def test_college_football_season_range_measures_the_middle_seasons():
    schedules, stats = {}, {}
    for offset, season in enumerate(SEASONS):
        games = [f"{season}-{index}" for index in range(4)]
        schedules[season] = pl.DataFrame({
            "game_id": games, "completed": [True] * 4, "season_type": ["regular"] * 4, "week": [1, 2, 3, 4],
            "date": [f"{season}-09-0{index + 1}" for index in range(4)], "home_team_id": ["1"] * 4, "away_team_id": ["2"] * 4,
            "home_team_name": ["Home"] * 4, "away_team_name": ["Away"] * 4, "home_score": [20 + offset * 7] * 4, "away_score": [17] * 4})
        stats[season] = pl.DataFrame({"game_id": games, "team_id": ["1"] * 4, "third_down_conversions": [4 + offset] * 4,
                                      "third_down_attempts": [10] * 4})
    request = AnalysisRequest(sport="cfb", question="How did third downs develop over three seasons?", analysis_domain="offense",
                              subject={"type": "team", "id": "1"}, metrics=["third_down_rate", "points_per_game"],
                              scope={"team": "1", "baseline_season": 2022, "comparison_season": 2024, "comparison_design": "full_seasons", "season_type": "ALL"})
    result = CFBPlugin().analyze(request, schedules, {season: _manifest(season) for season in SEASONS}, {"team_stats": stats})
    for metric in ("third_down_rate", "points_per_game"):
        seasonal = {item.context["season"]: item for item in result.aggregate_evidence if item.metric == f"seasonal_{metric}"}
        assert set(seasonal) == set(SEASONS), metric
        assert seasonal[2023].label.startswith("2023 · ") and seasonal[2023].sample_size == 4
    middle = {item.metric: item.value for item in result.aggregate_evidence if item.context.get("season") == 2023}
    assert middle["seasonal_third_down_rate"] == pytest.approx(0.5) and middle["seasonal_points_per_game"] == pytest.approx(27)
    endpoint = next(item for item in result.aggregate_evidence if item.metric == "third_down_rate")
    first = next(item for item in result.aggregate_evidence if item.metric == "seasonal_third_down_rate" and item.context["season"] == 2022)
    assert first.value == endpoint.baseline_value  # endpoints reuse the comparison's own values
    assert any(item.tool == "analyze_season_trends" for item in result.executions)
    assert any(chart.title.startswith("Season-by-season") for chart in result.charts)


def test_college_football_range_chart_plots_every_season():
    schedules, stats = {}, {}
    for offset, season in enumerate(SEASONS):
        games = [f"{season}-{index}" for index in range(4)]
        schedules[season] = pl.DataFrame({
            "game_id": games, "completed": [True] * 4, "season_type": ["regular"] * 4, "week": [1, 2, 3, 4],
            "date": [f"{season}-09-0{index + 1}" for index in range(4)], "home_team_id": ["1"] * 4, "away_team_id": ["2"] * 4,
            "home_team_name": ["Home"] * 4, "away_team_name": ["Away"] * 4, "home_score": [20 + offset * 7] * 4, "away_score": [17] * 4})
        stats[season] = pl.DataFrame({"game_id": games, "team_id": ["1"] * 4, "third_down_conversions": [4 + offset] * 4,
                                      "third_down_attempts": [10] * 4})
    request = AnalysisRequest(sport="cfb", question="How did third downs develop over three seasons?", analysis_domain="offense",
                              subject={"type": "team", "id": "1"}, metrics=["third_down_rate", "points_per_game"],
                              scope={"team": "1", "baseline_season": 2022, "comparison_season": 2024,
                                     "comparison_design": "full_seasons", "season_type": "ALL"})
    result = CFBPlugin().analyze(request, schedules, {season: _manifest(season) for season in SEASONS}, {"team_stats": stats})
    chart = result.charts[0]
    values = chart.specification["data"]["values"]
    assert chart.specification["usermeta"]["seriesLabels"] == ["2022", "2023", "2024"]
    for metric in {row["metric"] for row in values}:
        assert [row["season"] for row in values if row["metric"] == metric] == ["2022", "2023", "2024"]
    assert chart.specification["usermeta"]["missingPeriods"] == []


def test_range_chart_keeps_unmeasured_middle_seasons_as_gaps():
    from types import SimpleNamespace

    from sports_analyst.presentation.charts import season_range_comparison_spec

    item = SimpleNamespace(metric="rate", label="Rate", unit="rate", evidence_id="e", baseline_value=.4, comparison_value=.6,
                           context={"baseline_sample": 10, "comparison_sample": 12})
    middle = SimpleNamespace(metric="seasonal_rate", value=.5, sample_size=11, evidence_id="m", context={"season": 2022})
    spec, ids = season_range_comparison_spec([item], [middle], {2021: "2021", 2022: "2022", 2023: "2023", 2024: "2024"}, 2021, 2024)
    assert [(row["season"], row["value"]) for row in spec["data"]["values"]] == [("2021", .4), ("2022", .5), ("2024", .6)]
    assert ids == ["e", "m"]
    plot = spec["vconcat"][0]
    assert all(layer["mark"]["type"] != "line" for layer in plot["layer"])  # 2023 is not bridged
    assert all(layer["encoding"]["x"]["scale"]["domain"] == ["2021", "2022", "2023", "2024"] for layer in plot["layer"])
    assert spec["usermeta"]["missingPeriods"] == ["2023"]
