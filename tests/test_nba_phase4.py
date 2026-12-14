"""NBA player defense, published season statistics, possession outcomes and opponent-adjusted ratings."""

from __future__ import annotations

import statistics

import polars as pl
import pytest
from test_nba_analysis import SHOOTER, _data, _request

from sports_analyst.application.preparation import requirements
from sports_analyst.models import AnalysisRequest, AnalysisScope, AnalysisSubject, AnalysisWindow
from sports_analyst.plugins.nba import NBAPlugin, _metric
from sports_analyst.plugins.nba_context import filter_team, franchise_rows, with_opponents
from sports_analyst.plugins.nba_possessions import _ordered_events, game_possessions

PLAYER = AnalysisSubject(type="player", id=SHOOTER, team_id="GSW")
TEAM = AnalysisSubject(type="team", id="GSW")


def _with_defense(supplemental: dict, steals: dict[int, int]) -> dict:
    for season, frame in supplemental["player_boxscores"].items():
        played = pl.col("minutes").is_not_null()
        supplemental["player_boxscores"][season] = frame.with_columns(
            pl.when(played).then(steals[season]).alias("steals"), pl.when(played).then(1).alias("blocks"),
            pl.when(played).then(3).alias("defensive_rebounds"), pl.when(played).then(2).alias("fouls"))
    return supplemental


def _lineups(def_ratings: tuple[float, float]) -> pl.DataFrame:
    return pl.DataFrame({
        "team_abbreviation": ["GS", "GS", "GS"],
        "group_id": [f"-{SHOOTER}-201-202-203-204-", f"-{SHOOTER}-205-202-203-204-", "-206-201-202-203-204-"],
        "def_rating": [def_ratings[0], def_ratings[1], 90.0], "poss": [100.0, 300.0, 200.0],
    })


def _player_season_stats(season: int, points: float, with_blocks: bool = True) -> pl.DataFrame:
    stats = [("averages", "avgPoints", points), ("averages", "fieldGoalPct", 51.3), ("averages", "gamesPlayed", 70.0)]
    if with_blocks:
        stats.append(("averages", "avgBlocks", 0.5))
    rows = [{"season": season, "athlete_id": SHOOTER, "athlete_display_name": "Shooter", "team_id": "9", "team_slug": "golden-state",
             "category": category, "stat_name": name, "value": value} for category, name, value in stats]
    rows.append({"season": season, "athlete_id": "999", "athlete_display_name": "Other", "team_id": "2", "team_slug": "boston",
                 "category": "averages", "stat_name": "avgPoints", "value": 30.0})
    return pl.DataFrame(rows)


def _team_season_stats(season: int, points: float) -> pl.DataFrame:
    rows = [{"season": season, "team_id": team_id, "team_abbreviation": code, "category": category, "stat_name": name, "value": value}
            for team_id, code, scale in (("9", "GS", 1.0), ("2", "BOS", 0.9))
            for category, name, value in (("offensive", "avgPoints", points * scale), ("general", "avgRebounds", 44.0),
                                          ("offensive", "fieldGoalPct", 47.24), ("general", "gamesPlayed", 82.0))]
    return pl.DataFrame(rows)


def _full_season_request(subject: AnalysisSubject, metrics=(), segment: str | None = None) -> AnalysisRequest:
    return AnalysisRequest(
        sport="nba", subject=subject, question="How did the published season numbers change?", analysis_domain="published",
        metrics=list(metrics),
        scope=AnalysisScope(team="GSW", comparison_design="full_seasons", season_type="ALL",
                            baseline=AnalysisWindow(season=2025, segment=segment), comparison=AnalysisWindow(season=2026, segment=segment)))


def test_player_defense_rates_on_court_rating_and_game_splits():
    datasets, manifests, supplemental = _data()
    supplemental = _with_defense(supplemental, {2025: 1, 2026: 2})
    supplemental["lineups"] = {2025: _lineups((112.0, 108.0)), 2026: _lineups((110.0, 100.0))}
    plugin = NBAPlugin()
    request = _request(PLAYER, "defense")
    assert plugin._selected_metrics(request) == ["steals_per_36", "blocks_per_36", "defensive_rebounds_per_36", "fouls_per_36",
                                                 "on_court_defensive_rating"]
    assert {"lineups", "player_boxscores"} <= plugin.required_supplemental_datasets(request)
    result = plugin.analyze(request, datasets, manifests, supplemental, {})
    evidence = {item.metric: item for item in result.aggregate_evidence}
    assert evidence["steals_per_36"].baseline_value == pytest.approx(36 * 8 / 272)
    assert evidence["steals_per_36"].comparison_value == pytest.approx(36 * 16 / 272)
    assert evidence["steals_per_36"].unit == "per 36 minutes"
    assert evidence["fouls_per_36"].comparison_value == pytest.approx(36 * 16 / 272)
    on_court = evidence["on_court_defensive_rating"]
    # Possession-weighted over the two units that include the player; the unit without the player is excluded.
    assert on_court.baseline_value == pytest.approx((112 * 100 + 108 * 300) / 400)
    assert on_court.comparison_value == pytest.approx((110 * 100 + 100 * 300) / 400)
    assert on_court.sample_size == 400 and on_court.confidence_low is None
    assert "not individual defense" in on_court.caveats[0]
    split_tool = next(item for item in result.executions if item.tool == "analyze_situational_split")
    assert split_tool.parameters["splits"] == ["home_away", "rest"]
    assert not any(item.tool == "benchmark_against_league" for item in result.executions)


def test_player_defense_omits_on_court_rating_without_lineups():
    datasets, manifests, supplemental = _data()
    supplemental = _with_defense(supplemental, {2025: 1, 2026: 2})
    result = NBAPlugin().analyze(_request(PLAYER, "defense"), datasets, manifests, supplemental, {})
    assert "on_court_defensive_rating" not in {item.metric for item in result.aggregate_evidence}
    assert any("On-court defensive rating needs" in caveat for caveat in result.caveats)


def test_player_defense_per_100_uses_on_court_possession_share():
    datasets, manifests, supplemental = _data()
    supplemental = _with_defense(supplemental, {2025: 1, 2026: 2})
    rows = _metric(supplemental["player_boxscores"][2026].filter(pl.col("player_id") == SHOOTER).with_columns(
        pl.lit(240.0).alias("tm_minutes"), pl.lit(100.0).alias("tm_possessions")), "steals_per_100", "player")
    # 34 of 48 minutes on a 100-possession team is 70.83 possessions per game.
    assert rows == pytest.approx(100 * 16 / (8 * 100 * 34 / 48))


def test_published_player_season_stats_stay_separate_and_missing_stays_missing():
    datasets, manifests, supplemental = _data()
    supplemental["player_season_stats"] = {2025: _player_season_stats(2025, 22.0, with_blocks=False),
                                           2026: _player_season_stats(2026, 25.5)}
    plugin = NBAPlugin()
    request = _full_season_request(PLAYER, ["published_points_per_game", "published_field_goal_pct", "published_blocks_per_game"])
    assert "player_season_stats" in plugin.required_supplemental_datasets(request)
    assert [call.tool for call in plugin.default_plan(request).calls] == [
        "validate_analysis_scope", "compare_time_windows", "find_representative_possessions"]
    result = plugin.analyze(request, datasets, manifests, supplemental, {})
    evidence = {item.metric: item for item in result.aggregate_evidence}
    points = evidence["published_points_per_game"]
    assert (points.baseline_value, points.comparison_value, points.value) == (22.0, 25.5, 3.5)
    assert points.sample_size == 70 and points.context["source"] == "espn_published_season_stats"
    assert any("every team" in caveat for caveat in points.caveats)
    assert evidence["published_field_goal_pct"].comparison_value == pytest.approx(0.513)
    # ESPN did not publish blocks for the baseline season, so the metric is missing rather than zero.
    assert "published_blocks_per_game" not in evidence
    assert {item.metric for item in result.aggregate_evidence if item.metric.startswith("seasonal_")} >= {
        "seasonal_published_points_per_game"}
    tools = {item.tool for item in result.executions}
    assert "analyze_game_trends" not in tools and "analyze_situational_split" not in tools


def test_published_team_season_stats_and_full_season_requirement():
    datasets, manifests, supplemental = _data()
    supplemental["team_season_stats"] = {2025: _team_season_stats(2025, 110.0), 2026: _team_season_stats(2026, 114.0)}
    plugin = NBAPlugin()
    result = plugin.analyze(_full_season_request(TEAM), datasets, manifests, supplemental, {})
    evidence = {item.metric: item for item in result.aggregate_evidence}
    assert (evidence["published_points_per_game"].baseline_value, evidence["published_points_per_game"].comparison_value) == (110.0, 114.0)
    assert evidence["published_field_goal_pct"].comparison_value == pytest.approx(0.4724)
    assert "published_assists_per_game" not in evidence
    with pytest.raises(ValueError, match="full-season comparisons"):
        plugin.analyze(_full_season_request(TEAM, segment="regular_season"), datasets, manifests, supplemental, {})
    segments = _request(TEAM, "published")
    with pytest.raises(ValueError, match="full-season comparisons"):
        plugin.analyze(segments, datasets, manifests, supplemental, {})
    required, _optional = requirements(_full_season_request(TEAM), False)
    assert "team_season_stats" in required


def test_team_possession_outcomes_offense_and_defense():
    datasets, manifests, supplemental = _data()
    plugin = NBAPlugin()
    offense = _request(TEAM, "offense")
    assert "compare_possession_outcomes" in [call.tool for call in plugin.default_plan(offense).calls]
    result = plugin.analyze(offense, datasets, manifests, supplemental, {})
    evidence = {item.metric: item for item in result.aggregate_evidence}
    # Each game: a made three, a layup (missed with a made free throw / made and-one), a made jumper after a
    # defensive rebound and a final miss. Four possessions per game, three of them scoring.
    assert evidence["possession_score_rate"].baseline_value == pytest.approx(0.75)
    assert evidence["points_per_possession"].baseline_value == pytest.approx(1.5)
    assert evidence["points_per_possession"].comparison_value == pytest.approx(2.0)
    assert evidence["possession_score_rate"].context["comparison_possessions"] == 32
    assert evidence["transition_possession_rate"].comparison_value == 0
    assert "not an official possession log" in evidence["possession_score_rate"].caveats[0]
    assert any(chart.title == "Possessions: how they ended" for chart in result.charts)
    defense = plugin.analyze(_request(TEAM, "defense"), datasets, manifests, supplemental, {})
    opponent = {item.metric: item for item in defense.aggregate_evidence}
    assert opponent["opponent_possession_score_rate"].comparison_value == pytest.approx(0.5)
    assert opponent["opponent_possession_score_rate"].context["side"] == "defense"


def test_possessions_mark_transition_and_second_chances():
    rows = [
        ("BOS", "Lost Ball Turnover", "Rival lost ball turnover (Shooter steals)", "5:00", False, False, 0),
        ("GS", "Driving Layup Shot", "Shooter makes driving layup", "4:55", True, True, 2),
        ("BOS", "Jump Shot", "Rival misses 20-foot jumper", "4:30", True, False, 0),
        ("BOS", "Offensive Rebound", "Rival offensive rebound", "4:28", False, False, 0),
        ("BOS", "Jump Shot", "Rival makes 3-foot jumper", "4:26", True, True, 2),
    ]
    frame = pl.DataFrame([{"game_id": "1", "play_id": str(index), "period": 1, "clock": clock, "team_abbreviation": team,
                           "type_text": kind, "description": text, "text": text, "shooting_play": shooting, "scoring_play": made,
                           "score_value": value}
                          for index, (team, kind, text, clock, shooting, made, value) in enumerate(rows, 1)])
    possessions = game_possessions(_ordered_events(frame, {"1"}))
    assert [(item.team, item.turnover, item.points, item.transition, item.offensive_rebound) for item in possessions] == [
        ("BOS", True, 0.0, False, False), ("GSW", False, 2.0, True, False), ("BOS", False, 2.0, False, True)]


def test_opponent_adjusted_ratings_leave_the_game_out():
    datasets, manifests, supplemental = _data()
    result = NBAPlugin().analyze(_request(TEAM, "offense"), datasets, manifests, supplemental, {})
    evidence = {item.metric: item for item in result.aggregate_evidence}
    adjusted = evidence["opponent_adjusted_offensive_rating"]
    assert adjusted.context["estimate"] is True and adjusted.context["method"] == "leave-one-game-out"
    assert "Estimate" in adjusted.caveats[0] and "(estimate)" in adjusted.label
    league = with_opponents(franchise_rows(supplemental["team_boxscores"][2026]))
    teams = {code: filter_team(league, code) for code in ("GSW", "BOS", "LAL")}
    average_defense = statistics.mean(_metric(frame, "defensive_rating", "team") for frame in teams.values())
    # Every game in the fixture is identical, so leaving one out does not move an opponent's rating.
    expected = (_metric(teams["GSW"], "offensive_rating", "team")
                - (_metric(teams["BOS"], "defensive_rating", "team") - average_defense))
    assert adjusted.comparison_value == pytest.approx(expected, abs=1e-4)
    assert adjusted.context["comparison_unadjusted"] == pytest.approx(_metric(teams["GSW"], "offensive_rating", "team"), abs=1e-4)
    net = evidence["opponent_adjusted_net_rating"]
    assert net.comparison_value == pytest.approx(
        adjusted.comparison_value - evidence["opponent_adjusted_defensive_rating"].comparison_value, abs=1e-4)
    assert sum(item.tool == "adjust_for_opponents" for item in result.executions) == 2
