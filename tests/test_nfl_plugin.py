from datetime import UTC, datetime

import polars as pl

from sports_analyst.models import (
    AnalysisRequest,
    AnalysisScope,
    AnalysisSubject,
    AnalysisWindow,
    DatasetManifest,
)
from sports_analyst.plugins.nfl import NFLPlugin


def manifest(season: int, columns: list[str], dataset: str = "play_by_play") -> DatasetManifest:
    return DatasetManifest(
        manifest_id=f"dataset-{dataset}-{season}",
        dataset=dataset,
        season=season,
        source_url="https://example.test",
        sha256="a" * 64,
        row_count=160,
        columns=columns,
        package_version="test",
        local_path=f"C:/data/{dataset}-{season}.parquet",
    )


def test_game_evidence_preserves_special_teams_distances_roles_and_outcomes():
    rows = [
        {"play_type": "field_goal", "field_goal_result": "made", "yardline_100": 24., "kick_distance": 42., "kicker_player_name": "Kicker"},
        {"play_type": "punt", "yardline_100": 76., "kick_distance": 60., "return_yards": 7., "punter_player_name": "Punter", "punt_returner_player_name": "Returner"},
        {"play_type": "kickoff", "yardline_100": 35., "kick_distance": 65., "return_yards": 22., "kicker_player_name": "Kicker", "kickoff_returner_player_name": "Returner"},
        {"play_type": "kickoff", "yardline_100": 35., "kick_distance": 65., "touchback": 1., "return_yards": 0.},
        {"play_type": "punt", "yardline_100": 60., "punt_blocked": 1.},
        {"play_type": "no_play", "field_goal_attempt": 1., "yardline_100": 24., "kick_distance": 42., "desc": "Field goal, NO PLAY"},
    ]
    frame = pl.DataFrame([{ "game_id": "2025_01_ARI_NO", "play_id": i + 1, "posteam": "ARI", "defteam": "NO", **row}
                          for i, row in enumerate(rows)], infer_schema_length=None)
    plays = NFLPlugin()._representative_plays(frame, "ARI", manifest(2025, frame.columns), "browser", include_all=True)
    kicks = [play.visualization.special_teams for play in plays]
    assert len(kicks) == 6 and kicks[0].result == "made" and kicks[0].kick_distance == 42
    assert kicks[1].kind == "punt" and kicks[1].kicker == "Punter" and kicks[1].return_yards == 7
    assert kicks[2].kicking_team == "NO" and kicks[2].receiving_team == "ARI"
    assert kicks[2].start_yards_to_goal == 65 and kicks[2].returner == "Returner"
    assert kicks[3].touchback and kicks[3].return_yards == 0
    assert kicks[4].blocked and kicks[4].kick_distance is None and kicks[5].no_play


def test_efficiency_diagnosis_is_deterministic_and_evidence_bound(pbp_pair) -> None:
    plugin = NFLPlugin()
    request = AnalysisRequest(
        question="Why did passing efficiency decline?",
        scope=AnalysisScope(team="KC", baseline_season=2024, comparison_season=2025),
    )
    frames = {
        season: frame.with_columns(pl.lit("BUF").alias("home_team"), pl.lit("KC").alias("away_team"))
        for season, frame in pbp_pair.items()
    }
    manifests = {season: manifest(season, frame.columns) for season, frame in frames.items()}
    first = plugin.analyze(request, frames, manifests)
    second = plugin.analyze(request, {year: frame.sample(fraction=1, shuffle=True, seed=37)
                                      for year, frame in frames.items()}, manifests)
    epa = next(item for item in first.aggregate_evidence if item.metric == "epa_per_dropback")
    assert epa.value == -0.1
    assert epa.sample_size == 160
    assert [item.evidence_id for item in first.aggregate_evidence] == [item.evidence_id for item in second.aggregate_evidence]
    assert [(item.value, item.confidence_low, item.confidence_high) for item in first.aggregate_evidence] == [
        (item.value, item.confidence_low, item.confidence_high) for item in second.aggregate_evidence]
    assert len(first.play_evidence) == 8
    assert {item.window for item in first.play_evidence} == {"baseline", "comparison"}
    assert {item.evidence_role for item in first.play_evidence} == {
        "typical",
        "metric_example",
        "supports_change",
        "counterexample",
    }
    assert len({item.game_id for item in first.play_evidence[:4]}) == 4
    assert [item.evidence_id for item in first.play_evidence] == [item.evidence_id for item in second.play_evidence]
    assert first.play_evidence[0].visualization is not None
    assert first.play_evidence[0].visualization.down is not None
    assert first.play_evidence[0].visualization.yards_gained is not None
    assert first.play_evidence[0].visualization.home_team_abbreviation == "BUF"
    assert first.play_evidence[0].visualization.away_team_abbreviation == "KC"
    assert first.charts
    assert first.charts[0].specification["usermeta"]["chartKind"] == "metric-rows"
    assert first.charts[0].specification["vconcat"]
    assert first.charts[0].specification["usermeta"]["seriesLabels"]
    assert first.charts[0].specification["vconcat"][0]["height"] == 120
    assert first.charts[0].specification["vconcat"][0]["layer"][0]["encoding"]["x"]["axis"]["labels"] is True
    assert first.charts[0].specification["vconcat"][0]["layer"][0]["encoding"]["x"]["field"] == "window"
    assert first.charts[0].specification["vconcat"][0]["layer"][0]["encoding"]["y"]["axis"]["format"] == ".2f"
    assert first.charts[0].specification["vconcat"][1]["layer"][0]["encoding"]["y"]["axis"]["format"] == ".1%"
    weekly = [item for item in first.aggregate_evidence if item.metric == "weekly_epa_per_dropback"]
    assert weekly and all(item.confidence_low is not None and item.confidence_high is not None for item in weekly)
    assert any(item.metric == "weekly_moving_average_epa_per_dropback" for item in first.aggregate_evidence)
    trend = next(item for item in first.aggregate_evidence if item.metric == "weekly_trend_classification_epa_per_dropback")
    assert trend.label in {
        "Weekly change pattern: sustained",
        "Weekly change pattern: mixed",
        "Weekly change pattern: outlier-concentrated",
    }
    benchmark_metrics = {item.metric for item in first.aggregate_evidence}
    assert {
        "league_percentile_epa_per_dropback",
        "league_rank_epa_per_dropback",
        "conference_rank_epa_per_dropback",
        "league_average_delta_epa_per_dropback",
    } <= benchmark_metrics
    assert "analyze_situational_split" in {item.tool for item in first.executions}




def test_nfl_player_analysis_supports_quarterback_receiving_and_rushing(pbp_pair) -> None:
    plugin = NFLPlugin()
    request = AnalysisRequest(
        question="How did Patrick Mahomes' quarterback performance change?",
        subject=AnalysisSubject(type="player", id="00-0033873", team_id="KC"),
        scope=AnalysisScope(team="KC", baseline_season=2024, comparison_season=2025),
        analysis_domain="quarterback",
        metrics=["qb_epa_per_dropback", "qb_sack_rate"],
    )
    manifests = {season: manifest(season, frame.columns) for season, frame in pbp_pair.items()}

    result = plugin.analyze(request, pbp_pair, manifests)

    quarterback_epa = next(item for item in result.aggregate_evidence if item.metric == "qb_epa_per_dropback")
    assert quarterback_epa.value == -0.1
    assert quarterback_epa.sample_size == 160
    assert result.play_evidence and all(play.visualization.passer == "Patrick Mahomes" for play in result.play_evidence)
    assert {execution.tool for execution in result.executions} >= {
        "compare_player_windows",
        "analyze_player_trends",
        "analyze_player_weekly_trends",
        "rank_player_game_outliers",
        "find_player_representative_plays",
    }
    consistency = next(item for item in result.aggregate_evidence if item.metric == "player_weekly_consistency_qb_epa_per_dropback")
    assert consistency.context["classification"] == "sustained"
    assert consistency.context["weeks_observed"] == 4
    assert len([item for item in result.aggregate_evidence if item.metric == "player_game_outlier_qb_epa_per_dropback"]) == 4
    assert next(item for item in result.aggregate_evidence if item.metric == "qb_sack_rate").context["analytical_role"] in {
        "supporting_signal", "counter_signal"
    }
    assert result.charts[0].specification["usermeta"]["chartKind"] == "metric-rows"
    # Every compared metric is measured per season, not just the primary one.
    seasonal = {(item.metric, item.context["season"]) for item in result.aggregate_evidence if item.metric.startswith("seasonal_")}
    assert seasonal == {(f"seasonal_{metric}", season) for metric in ("qb_epa_per_dropback", "qb_sack_rate") for season in (2024, 2025)}

    directory = pl.DataFrame(
        {
            "gsis_id": ["00-0033873"],
            "pfr_id": ["MahoPa00"],
            "display_name": ["Patrick Mahomes"],
        }
    )
    options = plugin.analysis_options([*manifests.values(), manifest(0, directory.columns, "players")])
    assert options.available_seasons == [2024, 2025]
    assert options.syncable_seasons[0] == 2026
    assert all(0 not in metric.available_seasons for metric in options.metrics)
    alias_result = plugin.analyze(
        request.model_copy(update={"subject": AnalysisSubject(type="player", id="MahoPa00", team_id="KC")}),
        pbp_pair,
        manifests,
        {"players": {0: directory}},
        {"players": {0: manifest(0, directory.columns, "players")}},
    )
    assert any(item.metric == "qb_epa_per_dropback" for item in alias_result.aggregate_evidence)

    receiving = plugin.analyze(
        AnalysisRequest(
            question="How did Travis Kelce's receiving efficiency change?",
            subject=AnalysisSubject(type="player", id="00-0030506", team_id="KC"),
            scope=request.scope,
            analysis_domain="receiving",
            metrics=["receiver_epa_per_target", "receiver_yards_per_target"],
        ),
        pbp_pair,
        manifests,
    )
    assert {item.metric for item in receiving.aggregate_evidence} >= {
        "receiver_epa_per_target",
        "receiver_yards_per_target",
    }
    assert receiving.play_evidence and all(play.visualization.receiver == "Travis Kelce" for play in receiving.play_evidence)

    rushing_frames = {
        season: frame.head(40).with_columns(
            pl.lit(0).alias("qb_dropback"),
            pl.lit(1).alias("rush_attempt"),
            pl.lit("run").alias("play_type"),
            pl.lit("00-0039999").alias("rusher_player_id"),
            pl.lit("Test Runner").alias("rusher_player_name"),
        )
        for season, frame in pbp_pair.items()
    }
    rushing_manifests = {season: manifest(season, frame.columns) for season, frame in rushing_frames.items()}
    rushing = plugin.analyze(
        AnalysisRequest(
            question="How did this player's rushing change?",
            subject=AnalysisSubject(type="player", id="00-0039999", team_id="KC"),
            scope=request.scope,
            analysis_domain="running",
            metrics=["rusher_epa_per_carry", "rusher_yards_per_carry"],
        ),
        rushing_frames,
        rushing_manifests,
    )
    assert {item.metric for item in rushing.aggregate_evidence} >= {
        "rusher_epa_per_carry",
        "rusher_yards_per_carry",
    }
    assert rushing.play_evidence and all(play.visualization.rusher == "Test Runner" for play in rushing.play_evidence)




def test_rushing_and_overall_offense_domains_scope_the_correct_plays(pbp_pair) -> None:
    plugin = NFLPlugin()
    frames: dict[int, pl.DataFrame] = {}
    for season, rush_epa in ((2024, 0.05), (2025, 0.15)):
        passing = pbp_pair[season].with_columns(pl.lit(0).alias("rush_attempt"))
        rushing = pl.DataFrame(
            [
                {
                    "season": season,
                    "season_type": "REG",
                    "week": game,
                    "game_id": f"{season}_0{game}_KC_BUF",
                    "play_id": 1000 + game * 100 + play,
                    "posteam": "KC",
                    "defteam": "BUF",
                    "qb_dropback": 0,
                    "rush_attempt": 1,
                    "play_type": "run",
                    "epa": rush_epa + (play % 5) * 0.01,
                    "success": 1,
                    "yards_gained": 12 if play % 5 == 0 else 4,
                    "ydstogo": 5,
                    "interception": 0,
                    "fumble_lost": int(play == 20),
                    "down": 1 + play % 3,
                    "yardline_100": 25 + play,
                    "score_differential": 0,
                    "desc": f"Synthetic rush play {play} in game {game}",
                }
                for game in range(1, 5)
                for play in range(1, 21)
            ]
        )
        frames[season] = pl.concat([passing, rushing], how="diagonal_relaxed")
    manifests = {season: manifest(season, frame.columns) for season, frame in frames.items()}
    scope = AnalysisScope(team="KC", baseline_season=2024, comparison_season=2025)

    rushing_result = plugin.analyze(
        AnalysisRequest(question="How did the run game change?", scope=scope, analysis_domain="rushing"), frames, manifests
    )
    rush_epa = next(item for item in rushing_result.aggregate_evidence if item.metric == "epa_per_rush")
    assert rush_epa.sample_size == 80
    assert rush_epa.value == 0.1
    assert all("rush play" in play.description for play in rushing_result.play_evidence)

    offense_result = plugin.analyze(
        AnalysisRequest(question="How did the full offense change?", scope=scope, analysis_domain="offense"), frames, manifests
    )
    overall_epa = next(item for item in offense_result.aggregate_evidence if item.metric == "epa_per_play")
    assert overall_epa.sample_size == 240
    assert {item.metric for item in offense_result.aggregate_evidence} >= {
        "overall_success_rate",
        "overall_yards_per_play",
        "turnover_rate",
    }


def _defensive_frames(pbp_pair) -> dict[int, pl.DataFrame]:
    """KC's offense against BUF plus BUF's offense against KC's defense, with the same synthetic pattern."""
    frames = {}
    for season, offense in pbp_pair.items():
        defended = offense.with_columns(
            pl.lit("BUF").alias("posteam"),
            pl.lit("KC").alias("defteam"),
            (pl.col("play_id") + 500).alias("play_id"),
            (pl.col("yards_gained") >= 10).cast(pl.Int64).alias("first_down"),
            pl.format("Synthetic BUF pass play {}", pl.col("play_id")).alias("desc"),
        )
        frames[season] = pl.concat([offense.with_columns(pl.lit(0).alias("first_down")), defended],
                                   how="diagonal_relaxed").with_columns(pl.lit(0).alias("fumble_lost"))
    return frames


def _participation(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.select(
        pl.col("game_id").alias("nflverse_game_id"),
        pl.col("play_id"),
        pl.when(pl.col("play_id") % 2 == 0).then(pl.lit("MAN_COVERAGE")).otherwise(pl.lit("ZONE_COVERAGE")).alias("defense_man_zone_type"),
        pl.when(pl.col("play_id") % 4 == 0).then(5).otherwise(4).alias("number_of_pass_rushers"),
        pl.when(pl.col("play_id") % 3 == 0).then(7).otherwise(6).alias("defenders_in_box"),
        pl.when(pl.col("play_id") % 2 == 0).then(pl.lit("3 CB, 2 DE, 2 DT, 1 FS, 2 ILB, 1 SS"))
        .otherwise(pl.lit("2 CB, 2 DE, 2 DT, 1 FS, 3 ILB, 1 SS")).alias("defense_personnel"),
        pl.lit(1.0).alias("was_pressure"),
        # The 2023+ format lists all eleven players; it normalizes to "11" and "12".
        pl.when(pl.col("play_id") % 2 == 0).then(pl.lit("1 C, 2 G, 1 QB, 1 RB, 2 T, 1 TE, 3 WR"))
        .otherwise(pl.lit("1 C, 2 G, 1 QB, 1 RB, 2 T, 2 TE, 2 WR")).alias("offense_personnel"),
        pl.when(pl.col("play_id") % 2 == 0).then(pl.lit("SHOTGUN")).otherwise(pl.lit("UNDER CENTER")).alias("offense_formation"),
    )


def test_defense_domain_measures_the_opponent_plays_against_the_team(pbp_pair) -> None:
    plugin = NFLPlugin()
    frames = _defensive_frames(pbp_pair)
    manifests = {season: manifest(season, frame.columns) for season, frame in frames.items()}
    participation = {season: _participation(frame) for season, frame in frames.items()}
    participation_manifests = {season: manifest(season, participation[season].columns, "participation") for season in frames}
    request = AnalysisRequest(
        question="Did the defense improve?",
        scope=AnalysisScope(team="KC", baseline_season=2024, comparison_season=2025),
        analysis_domain="defense",
        metrics=["epa_per_play_allowed", "defensive_sack_rate", "takeaway_rate", "third_down_stop_rate", "explosive_play_rate_allowed"],
    )
    result = plugin.analyze(request, frames, manifests, {"participation": participation}, {"participation": participation_manifests})
    evidence = {item.metric: item for item in result.aggregate_evidence}

    # Only BUF's 160 dropbacks against KC count; KC's own offense is excluded.
    allowed = evidence["epa_per_play_allowed"]
    assert allowed.sample_size == 160 and allowed.value == -0.1
    assert evidence["defensive_sack_rate"].comparison_value == 0.075  # plays 13, 26 and 39 of each 40-play game
    assert evidence["takeaway_rate"].comparison_value == 0.025  # play 37 of each game
    defended = frames[2025].filter(pl.col("defteam") == "KC")
    third_downs = defended.filter(pl.col("down") == 3)
    assert evidence["third_down_stop_rate"].comparison_value == round(1 - third_downs["first_down"].mean(), 6)
    assert evidence["explosive_play_rate_allowed"].comparison_value == round((defended["yards_gained"] >= 20).mean(), 6)

    # Participation context becomes defensive breakdowns.
    situational = {item.label for item in result.aggregate_evidence if item.metric.startswith("situational_epa_per_play_allowed__")}
    assert {"Man or zone: man", "Man or zone: zone", "Pass rushers: 5+ rushers", "Box count: 7+ in box",
            "Defensive personnel: nickel", "Defensive personnel: base",
            "Offensive personnel: 11", "Offensive personnel: 12"} <= situational
    assert next(item for item in result.aggregate_evidence if item.metric == "participation_pressure_rate").label == "Pressure rate generated"

    # Offense-only tools are skipped; plays come from the opponent's possessions.
    tools = {item.tool for item in result.executions}
    assert not tools & {"compare_player_usage", "analyze_qb_receiver_pairs"}
    assert result.play_evidence and all(play.team == "KC" and play.visualization.possession_team == "BUF"
                                        for play in result.play_evidence)
    assert result.charts[0].title.startswith("Defense")
    # EPA allowed is accounted by phase from the defense's side and reconciles to the overall change.
    accounting = {item.label: item for item in result.aggregate_evidence if item.metric == "epa_phase_contribution"}
    assert {"Passes allowed (non-turnover, non-sack)", "Sacks by the defense (non-turnover)", "Takeaways"} <= set(accounting)
    assert round(sum(item.value for item in accounting.values()), 6) == allowed.value
    assert result.charts[-1].title == "Where the EPA/play allowed change came from"

    plan_tools = {call.tool for call in plugin.default_plan(request).calls}
    assert "find_representative_plays" in plan_tools and not plan_tools & {"compare_player_usage", "analyze_qb_receiver_pairs"}
    assert plugin.explain_metric("epa_per_play_allowed").higher_is_better is False
    assert plugin.explain_metric("takeaway_rate").higher_is_better is True
    options = plugin.analysis_options([*manifests.values(), *participation_manifests.values()])
    assert next(item for item in options.analysis_domains if item["value"] == "defense")["subject_type"] == "team"
    assert next(item for item in options.split_dimensions if item.value == "man_zone").available_seasons == [2024, 2025]


def test_defender_analysis_measures_per_snap_credits_on_the_field(pbp_pair) -> None:
    import pytest

    plugin = NFLPlugin()
    defender = "00-0000001"
    frames = {
        season: frame.with_columns(
            pl.when((pl.col("defteam") == "KC") & (pl.col("sack") == 1)).then(pl.lit(defender)).alias("sack_player_id"),
            pl.when((pl.col("defteam") == "KC") & (pl.col("play_id") % 5 == 0)).then(pl.lit(defender)).alias("solo_tackle_1_player_id"),
            pl.when(pl.col("defteam") == "KC").then(pl.lit("KC")).alias("solo_tackle_1_team"),
        ).with_columns(
            pl.when(pl.col("sack_player_id").is_not_null()).then(pl.lit("T.Defender")).alias("sack_player_name"),
            pl.when(pl.col("solo_tackle_1_player_id").is_not_null()).then(pl.lit("T.Defender")).alias("solo_tackle_1_player_name"),
        )
        for season, frame in _defensive_frames(pbp_pair).items()
    }
    manifests = {season: manifest(season, frame.columns) for season, frame in frames.items()}
    # He plays the even-numbered snaps; another defender is always on the field.
    participation = {
        season: frame.select(
            pl.col("game_id").alias("nflverse_game_id"), "play_id",
            pl.when(pl.col("play_id") % 2 == 0).then(pl.lit(f"{defender};00-0000002")).otherwise(pl.lit("00-0000002"))
            .alias("defense_players"),
        )
        for season, frame in frames.items()
    }
    request = AnalysisRequest(
        question="Did he make more plays?",
        subject=AnalysisSubject(type="player", id=defender, team_id="KC", display_name="Test Defender"),
        scope=AnalysisScope(team="KC", baseline_season=2024, comparison_season=2025),
        analysis_domain="defender",
        metrics=["defender_havoc_rate", "defender_snaps_per_game", "defender_sack_rate", "defender_tackle_rate"],
    )
    supplemental = {"participation": participation}
    supplemental_manifests = {"participation": {season: manifest(season, participation[season].columns, "participation")
                                                for season in frames}}
    result = plugin.analyze(request, frames, manifests, supplemental, supplemental_manifests)
    evidence = {item.metric: item for item in result.aggregate_evidence}

    on_field = frames[2025].filter((pl.col("defteam") == "KC") & (pl.col("play_id") % 2 == 0))
    assert evidence["defender_snaps_per_game"].sample_size == on_field.height == 80
    assert evidence["defender_snaps_per_game"].comparison_value == 20
    # Only his snaps count: sacks on plays he sat out are not his.
    assert evidence["defender_sack_rate"].comparison_value == round(on_field["sack"].mean(), 6)
    assert evidence["defender_tackle_rate"].comparison_value == round((on_field["play_id"] % 5 == 0).mean(), 6)
    assert evidence["defender_havoc_rate"].comparison_value == evidence["defender_sack_rate"].comparison_value
    assert result.play_evidence and all(play.team == "KC" for play in result.play_evidence)
    assert {play.visualization.defensive_playmakers[0].role for play in result.play_evidence} <= {"Sack", "Tackle"}
    assert {call.tool for call in plugin.default_plan(request).calls} >= {"compare_player_windows", "compare_player_published_stats"}
    assert plugin.explain_metric("defender_epa_allowed_on_field").higher_is_better is False

    # Search credits defensive roles to the defender focus.
    found = plugin.resolve_players("00-0000001", [(2025, frames[2025])])
    assert found and found[0].seasons_by_domain["defender"] == [2025] and found[0].teams == ["KC"]

    with pytest.raises(ValueError, match="needs the Participation package for 2024"):
        plugin.analyze(request, frames, manifests)


def test_defensive_playmakers_name_each_defender_once_and_skip_offensive_tacklers() -> None:
    from sports_analyst.plugins.nfl_presentation import defensive_playmakers

    sack_fumble = {
        "defteam": "DET", "sack_player_name": "A.Hutchinson", "forced_fumble_player_1_player_name": "A.Hutchinson",
        "forced_fumble_player_1_team": "DET", "fumble_recovery_1_player_name": "T.Nowaske", "fumble_recovery_1_team": "DET",
        "qb_hit_1_player_name": "A.Hutchinson", "solo_tackle_1_player_name": "A.Hutchinson", "solo_tackle_1_team": "DET",
    }
    # The sacker keeps the forced fumble; his QB hit and tackle are implied and dropped.
    assert defensive_playmakers(sack_fumble) == [
        {"role": "Sack", "players": ["A.Hutchinson"]},
        {"role": "Forced fumble", "players": ["A.Hutchinson"]},
        {"role": "Fumble recovery", "players": ["T.Nowaske"]},
    ]
    # After an interception the return is tackled by the offense, which is not a defensive credit.
    interception = {
        "defteam": "DET", "interception_player_name": "K.Joseph", "pass_defense_1_player_name": "K.Joseph",
        "solo_tackle_1_player_name": "J.Love", "solo_tackle_1_team": "GB",
    }
    assert defensive_playmakers(interception) == [{"role": "Interception", "players": ["K.Joseph"]}]
    run = {"defteam": "DET", "tackle_for_loss_1_player_name": "J.Campbell", "solo_tackle_1_player_name": "J.Campbell",
           "solo_tackle_1_team": "DET", "assist_tackle_1_player_name": "A.Anzalone", "assist_tackle_1_team": "DET"}
    assert defensive_playmakers(run) == [
        {"role": "Tackle for loss", "players": ["J.Campbell"]},
        {"role": "Tackle", "players": ["A.Anzalone"]},
    ]
    assert defensive_playmakers({"defteam": "DET"}) == []


def test_personnel_and_formation_normalize_across_participation_formats() -> None:
    from sports_analyst.plugins.nfl_shared import _formation_family, _offense_personnel_group

    personnel = pl.DataFrame({"value": [
        "1 RB, 1 TE, 3 WR", "2 RB, 1 TE, 2 WR", "1 C, 2 G, 1 QB, 1 RB, 2 T, 2 TE, 2 WR", "1 C, 2 G, 1 QB, 1 FB, 1 RB, 2 T, 1 TE, 2 WR",
        "6 OL, 1 RB, 2 TE, 1 WR", "5 WR", "11", None, "2 CB, 2 DE, 2 DT",
    ]})
    assert personnel.select(_offense_personnel_group(pl.col("value")).alias("value"))["value"].to_list() == [
        "11", "21", "12", "21", "12", "00", "11", None, None]
    formation = pl.DataFrame({"value": ["SHOTGUN", "EMPTY", "SINGLEBACK", "I_FORM", "UNDER CENTER", "PISTOL", "WILDCAT", None]})
    assert formation.select(_formation_family(pl.col("value")).alias("value"))["value"].to_list() == [
        "shotgun", "shotgun", "under center", "under center", "under center", "pistol", "wildcat", None]


def test_defensive_opponent_adjustment_compares_against_each_offense_baseline() -> None:
    from sports_analyst.plugins.nfl_shared import _opponent_adjusted_epa

    league = pl.DataFrame({
        "game_id": ["g1"] * 30 + ["g2"] * 30,
        "posteam": ["BUF"] * 60,
        "defteam": ["NYJ"] * 30 + ["KC"] * 30,
        "qb_dropback": [1] * 60,
        "epa": [0.2] * 30 + [0.0] * 30,
    })
    target = league.filter(pl.col("defteam") == "KC").with_columns(pl.col("epa").alias("_epa"))
    # BUF usually gains 0.2 EPA/play against other defenses; KC held it to 0.0.
    assert _opponent_adjusted_epa(league, target, "KC", "defense") == -0.2


def test_selected_metrics_and_week_windows_constrain_analysis(pbp_pair) -> None:
    plugin = NFLPlugin()
    request = AnalysisRequest(
        question="Did sack rate change in the first half?",
        scope=AnalysisScope(
            team="KC",
            baseline=AnalysisWindow(season=2024, weeks=(1, 2)),
            comparison=AnalysisWindow(season=2025, weeks=(1, 2)),
        ),
        metrics=["sack_rate"],
    )
    manifests = {season: manifest(season, frame.columns) for season, frame in pbp_pair.items()}
    result = plugin.analyze(request, pbp_pair, manifests)
    requested = [item for item in result.aggregate_evidence if item.metric == "sack_rate"]
    assert len(requested) == 1
    assert requested[0].sample_size == 80
    assert {item.tool for item in result.executions} >= {
        "compare_time_windows",
        "analyze_weekly_trends",
        "rank_game_outliers",
        "benchmark_against_league",
        "decompose_metric_change",
        "compare_play_mix",
        "identify_change_points",
        "find_representative_plays",
    }
    comparison_execution = next(item for item in result.executions if item.tool == "compare_time_windows")
    assert comparison_execution.parameters["baseline"]["weeks"] == (1, 2)


def test_player_and_supplemental_context_tools(pbp_pair) -> None:
    plugin = NFLPlugin()
    request = AnalysisRequest(
        question="Did personnel and availability contribute to the decline?",
        scope=AnalysisScope(team="KC", baseline_season=2024, comparison_season=2025),
    )
    analysis_pbp = {
        2024: pbp_pair[2024],
        2025: pbp_pair[2025].with_columns(
            pl.when(pl.col("receiver_player_name") == "Rashee Rice")
            .then(pl.lit("Xavier Worthy"))
            .otherwise(pl.col("receiver_player_name"))
            .alias("receiver_player_name"),
            pl.when(pl.col("receiver_player_id") == "00-0039064")
            .then(pl.lit("00-0039912"))
            .otherwise(pl.col("receiver_player_id"))
            .alias("receiver_player_id"),
        ),
    }
    rosters = {
        2024: pl.DataFrame(
            {
                "team": ["KC", "KC", "KC"],
                "position": ["QB", "WR", "TE"],
                "gsis_id": ["00-0033873", "00-0039064", "00-0030506"],
                "full_name": ["Patrick Mahomes", "Rashee Rice", "Travis Kelce"],
            }
        ),
        2025: pl.DataFrame(
            {
                "team": ["KC", "KC", "KC", "KC"],
                "position": ["QB", "WR", "WR", "TE"],
                "gsis_id": ["00-0033873", "00-0039064", "00-0039912", "00-0030506"],
                "full_name": ["Patrick Mahomes", "Rashee Rice", "Xavier Worthy", "Travis Kelce"],
            }
        ),
    }
    injuries = {
        2024: pl.DataFrame(
            {
                "team": ["KC"],
                "week": [2],
                "full_name": ["Rashee Rice"],
                "position": ["WR"],
                "report_status": ["Questionable"],
                "last_modified": [datetime(2024, 9, 1, tzinfo=UTC)],
            }
        ),
        2025: pl.DataFrame(
            {
                "team": ["KC", "KC"],
                "week": [2, 3],
                "full_name": ["Rashee Rice", "Rashee Rice"],
                "position": ["WR", "WR"],
                "report_status": ["Out", "Out"],
                "last_modified": [datetime(2025, 9, 1, tzinfo=UTC), datetime(2025, 9, 8, tzinfo=UTC)],
            }
        ),
    }
    snap_counts = {}
    for season in (2024, 2025):
        players = (
            [("Patrick Mahomes", "QB", 60), ("Rashee Rice", "WR", 50), ("Travis Kelce", "TE", 40)]
            if season == 2024
            else [("Patrick Mahomes", "QB", 60), ("Xavier Worthy", "WR", 48), ("Travis Kelce", "TE", 40)]
        )
        snap_counts[season] = pl.DataFrame(
            [
                {"team": "KC", "week": week, "player": player, "position": position, "offense_snaps": snaps}
                for week in range(1, 5)
                for player, position, snaps in players
            ]
        )
    nextgen = {
        2024: pl.DataFrame({"team_abbr": ["KC"], "week": [1], "avg_time_to_throw": [2.8]}),
        2025: pl.DataFrame({"team_abbr": ["KC"], "week": [1], "avg_time_to_throw": [3.0]}),
    }
    schedules = {
        2024: pl.DataFrame({"week": [1], "home_team": ["KC"], "away_team": ["BUF"], "home_score": [27], "away_score": [20]}),
        2025: pl.DataFrame({"week": [1], "home_team": ["BUF"], "away_team": ["KC"], "home_score": [24], "away_score": [20]}),
    }
    participation = {}
    ftn_charting = {}
    weekly_rosters = {}
    depth_charts = {}
    nextgen_receiving = {}
    nextgen_rushing = {}
    pfr_passing = {}
    for season in (2024, 2025):
        receiver_id = "00-0039064" if season == 2024 else "00-0039912"
        receiver_name = "Rashee Rice" if season == 2024 else "Xavier Worthy"
        play_rows = analysis_pbp[season].select("game_id", "play_id", "week").iter_rows(named=True)
        participation[season] = pl.DataFrame(
            [
                {
                    "nflverse_game_id": row["game_id"],
                    "play_id": row["play_id"],
                    "week": row["week"],
                    "possession_team": "KC",
                    "offense_players": f"00-0033873;{receiver_id};00-0030506",
                    "offense_names": f"Patrick Mahomes;{receiver_name};Travis Kelce",
                    "offense_positions": "QB;WR;TE",
                    "defense_names": "T.J. Watt;Minkah Fitzpatrick",
                    "defense_positions": "EDGE;S",
                    "defense_personnel": "2 DL, 4 LB, 5 DB",
                    "defenders_in_box": 6 if season == 2024 else 7,
                    "number_of_pass_rushers": 4 if season == 2024 else 5,
                    "was_pressure": season == 2025,
                    "route": "SLANT",
                    "defense_man_zone_type": "MAN" if season == 2025 else "ZONE",
                    "defense_coverage_type": "COVER_1" if season == 2025 else "COVER_3",
                }
                for row in play_rows
            ]
        )
        ftn_charting[season] = participation[season].select(
            pl.col("nflverse_game_id"),
            pl.col("play_id").alias("nflverse_play_id"),
        ).with_columns(
            pl.lit(season == 2025).alias("is_motion"),
            pl.lit(False).alias("is_no_huddle"),
            pl.lit(season == 2025).alias("is_play_action"),
            pl.lit(False).alias("is_rpo"),
            pl.lit(False).alias("is_screen_pass"),
            pl.lit(4 if season == 2024 else 5).alias("n_pass_rushers"),
            pl.lit("R").alias("starting_hash"),
            pl.lit("SHOTGUN").alias("qb_location"),
            pl.lit(1).alias("n_offense_backfield"),
            pl.lit(7).alias("n_defense_box"),
            pl.lit(1 if season == 2024 else 2).alias("n_blitzers"),
            pl.lit(False).alias("is_trick_play"),
            pl.lit(season == 2025).alias("is_qb_out_of_pocket"),
            pl.lit(False).alias("is_interception_worthy"),
            pl.lit(False).alias("is_throw_away"),
            pl.lit("FIRST").alias("read_thrown"),
            pl.lit(False).alias("is_contested_ball"),
            pl.lit(False).alias("is_created_reception"),
            pl.lit(False).alias("is_qb_sneak"),
            pl.lit(False).alias("is_qb_fault_sack"),
            pl.datetime(season, 1, 1, time_zone="UTC").alias("loaded_at"),
        )
        weekly_rosters[season] = pl.DataFrame(
            [
                {
                    "team": "KC",
                    "week": week,
                    "gsis_id": receiver_id,
                    "full_name": receiver_name,
                    "position": "WR",
                    "status": "ACT",
                }
                for week in range(1, 5)
            ]
        )
        depth_charts[season] = pl.DataFrame(
            [
                {
                    "team": "KC",
                    "week": week,
                    "gsis_id": receiver_id,
                    "player_name": receiver_name,
                    "pos_abb": "WR",
                    "pos_rank": 1,
                }
                for week in range(1, 5)
            ]
        )
        nextgen_receiving[season] = pl.DataFrame(
            {"team_abbr": ["KC"], "week": [1], "avg_separation": [2.5 if season == 2024 else 3.0]}
        )
        nextgen_rushing[season] = pl.DataFrame(
            {"team_abbr": ["KC"], "week": [1], "rush_yards_over_expected_per_att": [0.1 if season == 2024 else 0.4]}
        )
        pfr_passing[season] = pl.DataFrame(
            {"team": ["KC"], "week": [1], "times_pressured_pct": [20.0 if season == 2024 else 25.0]}
        )
    supplemental = {
        "rosters": rosters,
        "injuries": injuries,
        "snap_counts": snap_counts,
        "nextgen_passing": nextgen,
        "schedules": schedules,
        "participation": participation,
        "weekly_rosters": weekly_rosters,
        "depth_charts": depth_charts,
        "nextgen_receiving": nextgen_receiving,
        "nextgen_rushing": nextgen_rushing,
        "ftn_charting": ftn_charting,
        "pfr_passing": pfr_passing,
    }
    supplemental_manifests = {
        dataset: {season: manifest(season, frame.columns, dataset) for season, frame in frames.items()}
        for dataset, frames in supplemental.items()
    }
    manifests = {season: manifest(season, frame.columns) for season, frame in analysis_pbp.items()}

    result = plugin.analyze(request, analysis_pbp, manifests, supplemental, supplemental_manifests)
    executed = {item.tool for item in result.executions}
    assert {
        "compare_player_usage",
        "build_player_week_dataset",
        "analyze_position_group_availability",
        "analyze_lineup_continuity",
        "decompose_lineup_continuity",
        "analyze_qb_receiver_pairs",
        "get_roster_context",
        "analyze_starter_availability",
        "summarize_injured_or_inactive_players",
        "join_nextgen_passing_metrics",
        "join_schedule_context",
        "join_participation_context",
        "join_depth_chart_context",
        "join_nextgen_receiving_metrics",
        "join_nextgen_rushing_metrics",
        "join_ftn_charting",
        "join_pfr_advanced_stats",
    } <= executed
    metrics = {item.metric for item in result.aggregate_evidence}
    assert {
        "receiver_target_share",
        "player_opportunity_share",
        "position_group_availability_rate",
        "lineup_returning_snap_share",
        "lineup_turnover_position_contribution",
        "qb_receiver_epa_per_target",
        "unavailable_player_reports",
    } <= metrics
    overall_continuity = next(
        item for item in result.aggregate_evidence if item.metric == "lineup_returning_snap_share" and item.label.startswith("Overall")
    )
    assert 0 < float(overall_continuity.comparison_value) < 1
    wr_availability = next(
        item
        for item in result.aggregate_evidence
        if item.metric == "position_group_availability_rate" and item.label.startswith("WR")
    )
    assert float(wr_availability.comparison_value) < float(wr_availability.baseline_value)
    worthy_targets = next(
        item for item in result.aggregate_evidence if item.metric == "receiver_target_share" and "Xavier Worthy" in item.label
    )
    rice_targets = next(
        item for item in result.aggregate_evidence if item.metric == "receiver_target_share" and "Rashee Rice" in item.label
    )
    assert worthy_targets.baseline_value == 0
    assert rice_targets.comparison_value == 0
    assert "nextgen_avg_time_to_throw" in metrics
    assert "schedule_average_scoring_margin" in metrics
    assert {
        "participation_pressure_rate",
        "depth_chart_starter_continuity",
        "nextgen_receiving_avg_separation",
        "nextgen_rushing_rush_yards_over_expected_per_att",
        "ftn_is_motion",
        "pfr_passing_times_pressured_pct",
    } <= metrics
    assert result.play_evidence[0].visualization is not None
    assert result.play_evidence[0].visualization.coverage_type in {"COVER_1", "COVER_3"}
    assert result.play_evidence[0].visualization.starting_hash == "R"
    assert result.play_evidence[0].visualization.qb_location == "SHOTGUN"
    assert result.play_evidence[0].visualization.offense_names
    assert result.play_evidence[0].visualization.defense_names == ["T.J. Watt", "Minkah Fitzpatrick"]
    assert result.play_evidence[0].visualization.source_packages == ["play_by_play", "participation", "ftn_charting"]


def test_player_limit_keeps_recent_players_instead_of_cutting_the_alphabet(monkeypatch):
    from sports_analyst.plugins import nfl

    monkeypatch.setattr(nfl, "PLAYER_RESULT_LIMIT", 2)
    frame = pl.DataFrame({"passer_player_id": ["00-1", "00-2", "00-3"], "passer_player_name": ["Aaron Old", "Josh Allen", "Patrick Mahomes"],
                          "posteam": ["GB", "BUF", "KC"]})
    sources = [(2010, frame.head(1)), (2025, frame.tail(2))]
    assert [player.name for player in nfl.NFLPlugin().resolve_players("", sources)] == ["Josh Allen", "Patrick Mahomes"]


def test_latest_nfl_season_rolls_over_in_september():
    from datetime import date

    from sports_analyst.datasets.nfl_catalog import latest_syncable_season

    assert latest_syncable_season(date(2026, 12, 14)) == 2026
    assert latest_syncable_season(date(2027, 8, 31)) == 2026
    assert latest_syncable_season(date(2027, 9, 1)) == 2027


def test_nfl_player_season_range_chart_plots_every_season(pbp_pair) -> None:
    frames = {2023: pbp_pair[2024].with_columns(pl.lit(2023).cast(pbp_pair[2024].schema["season"]).alias("season"))
              if "season" in pbp_pair[2024].columns else pbp_pair[2024], **pbp_pair}
    request = AnalysisRequest(
        question="How did Patrick Mahomes develop across three seasons?",
        subject=AnalysisSubject(type="player", id="00-0033873", team_id="KC"),
        scope=AnalysisScope(team="KC", baseline_season=2023, comparison_season=2025, comparison_design="full_seasons"),
        analysis_domain="quarterback",
        metrics=["qb_epa_per_dropback", "qb_sack_rate"],
    )
    result = NFLPlugin().analyze(request, frames, {season: manifest(season, frame.columns) for season, frame in frames.items()})
    chart = result.charts[0]
    assert chart.specification["usermeta"]["seriesLabels"] == ["2023", "2024", "2025"]
    values = chart.specification["data"]["values"]
    for metric in {row["metric"] for row in values}:
        assert [row["season"] for row in values if row["metric"] == metric] == ["2023", "2024", "2025"]
