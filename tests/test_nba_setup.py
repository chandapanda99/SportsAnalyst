"""NBA setup options: custom date windows checked against synced schedules, and data-gated player domains."""

from __future__ import annotations

import polars as pl
import pytest
from test_nba_analysis import SHOOTER, _data

from sports_analyst.models import AnalysisRequest, AnalysisScope, AnalysisSubject, AnalysisWindow
from sports_analyst.plugins.nba import NBAPlugin
from sports_analyst.plugins.nba_segments import date_segment, segment_game_ids


def _date_request(baseline: tuple[str, str], comparison: tuple[str, str], season_type: str = "ALL") -> AnalysisRequest:
    return AnalysisRequest(
        sport="nba", subject=AnalysisSubject(type="team", id="GSW"), question="How did the offense change in these weeks?",
        analysis_domain="offense", metrics=["points_per_game", "effective_fg_pct"],
        scope=AnalysisScope(team="GSW", season_type=season_type, comparison_design="date_ranges",
                            baseline=AnalysisWindow(season=2025, start_date=baseline[0], end_date=baseline[1]),
                            comparison=AnalysisWindow(season=2026, start_date=comparison[0], end_date=comparison[1])))


def test_nba_offers_date_range_windows() -> None:
    options = NBAPlugin().analysis_options([])
    assert "date_ranges" in {item.value for item in options.comparison_windows}


def test_date_segments_select_scheduled_games_inclusively() -> None:
    _datasets, _manifests, supplemental = _data()
    schedule = supplemental["schedules"][2026]
    # Games fall on Nov 1, 2, 4, 5, 8, 9, 11 and 14, 2025.
    assert segment_game_ids(schedule, 2026, date_segment("2025-11-01", "2025-11-05")) == {"202600", "202601", "202602", "202603"}
    assert segment_game_ids(schedule, 2026, date_segment("2025-11-06", None)) == {"202604", "202605", "202606", "202607"}
    assert segment_game_ids(schedule, 2026, date_segment("2025-11-01", "2025-11-05", "playoffs")) == set()


def test_nba_date_range_report_measures_only_games_in_each_window() -> None:
    datasets, manifests, supplemental = _data()
    request = _date_request(("2024-11-06", "2024-11-14"), ("2025-11-01", "2025-11-05"))
    result = NBAPlugin().analyze(request, datasets, manifests, supplemental, {})
    points = next(item for item in result.aggregate_evidence if item.metric == "points_per_game")
    assert points.context["baseline_sample"] == 4 and points.context["comparison_sample"] == 4
    assert result.charts[0].title == "2024-11-06 to 2024-11-14 vs 2025-11-01 to 2025-11-05"
    assert {play.game_id for play in result.play_evidence if play.window == "comparison"} <= {"202600", "202601", "202602", "202603"}


def test_nba_date_ranges_are_validated_against_synced_schedules() -> None:
    datasets, manifests, supplemental = _data()
    with pytest.raises(ValueError, match="no 2024–25 NBA games in the synced schedule fall between 2024-07-01 and 2024-07-31"):
        NBAPlugin().analyze(_date_request(("2024-07-01", "2024-07-31"), ("2025-11-01", "2025-11-05")),
                            datasets, manifests, supplemental, {})
    without_schedule = {**supplemental, "schedules": {2025: supplemental["schedules"][2025]}}
    with pytest.raises(ValueError, match="needs the synced 2025–26 NBA schedule"):
        NBAPlugin().analyze(_date_request(("2024-11-06", "2024-11-14"), ("2025-11-01", "2025-11-05")),
                            datasets, manifests, without_schedule, {})


def test_player_domains_are_gated_by_recorded_box_score_activity() -> None:
    _datasets, _manifests, supplemental = _data()
    box = supplemental["player_boxscores"][2026].with_columns(
        pl.when(pl.col("player_id") == SHOOTER).then(0).otherwise(pl.col("assists")).alias("assists"),
        pl.lit(None, dtype=pl.Int64).alias("steals"), pl.lit(None, dtype=pl.Int64).alias("blocks"),
        pl.lit(None, dtype=pl.Int64).alias("plus_minus"), pl.lit("Recorded name").alias("player_name"))
    box = box.with_columns(pl.when(pl.col("player_id") == SHOOTER).then(pl.lit("Shooter")).otherwise(pl.lit("Big")).alias("player_name"))
    players = {player.name: player for player in NBAPlugin().resolve_players("", [(2026, box)])}
    shooter, big = players["Shooter"], players["Big"]
    assert shooter.seasons_by_domain["scoring"] == [2026]
    assert shooter.seasons_by_domain["playmaking"] == []
    assert big.seasons_by_domain["playmaking"] == [2026]
    # Nothing is recorded for steals, blocks or plus/minus, so those domains are not offered.
    assert shooter.seasons_by_domain["defense"] == [] and shooter.seasons_by_domain["impact"] == []
    # Identity-only sources do not gate anything.
    roster = pl.DataFrame({"athlete_id": ["9"], "athlete_display_name": ["Roster Only"], "team_abbreviation": ["GS"]})
    assert NBAPlugin().resolve_players("", [(2026, roster)])[0].seasons_by_domain == {}


def test_player_domains_read_text_missing_and_non_finite_box_scores():
    box = pl.DataFrame({
        "athlete_id": ["1", "1", "2", "3"], "athlete_display_name": ["Plus", "Plus", "Idle", "Odd"],
        "team_abbreviation": ["BOS"] * 4, "minutes": [30.0, None, 0.0, float("nan")], "points": [0, 12, None, 0],
        "steals": [None, None, None, 1], "plus_minus": ["-5", None, "+3", "n/a"],
    })
    players = {player.name: player.seasons_by_domain for player in NBAPlugin().resolve_players("", [(2026, box)])}
    assert players["Plus"] | {} == {domain: [2026] if domain in {"scoring", "turnovers", "usage", "lineups", "impact"} else []
                                    for domain in players["Plus"]}
    assert not any(players["Idle"].values())
    assert [domain for domain, seasons in players["Odd"].items() if seasons] == ["defense"]
