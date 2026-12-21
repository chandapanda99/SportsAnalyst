from __future__ import annotations

from pydantic import BaseModel


class EvaluationCase(BaseModel):
    sport: str = "nfl"
    question: str
    expected_tools: list[str]
    expected_dimensions: list[str]


def evaluation_cases() -> list[EvaluationCase]:
    teams = ["KC", "BUF", "PHI", "SF", "DAL"]
    patterns = [
        ("Why did {team}'s passing efficiency decline?", ["epa_per_dropback", "success_rate", "sack_rate"]),
        ("What drove the change in {team}'s explosive passing?", ["explosive_pass_rate", "air_yards", "yards_after_catch"]),
        ("Did {team} improve because of situation mix or execution?", ["down", "offense_formation", "score_differential"]),
        ("How stable was {team}'s passing performance across the season?", ["week", "epa_per_dropback", "confidence_interval"]),
    ]
    nfl_cases = [
        EvaluationCase(
            question=pattern.format(team=team),
            expected_tools=[
                "validate_analysis_scope",
                "compare_time_windows",
                "analyze_weekly_trends",
                "rank_game_outliers",
                "benchmark_against_league",
                "analyze_situational_split",
                "decompose_metric_change",
                "adjust_for_opponents",
                "compare_play_mix",
                "identify_change_points",
                "build_player_week_dataset",
                "compare_player_usage",
                "analyze_position_group_availability",
                "analyze_lineup_continuity",
                "decompose_lineup_continuity",
                "analyze_qb_receiver_pairs",
                "find_representative_plays",
            ],
            expected_dimensions=dimensions,
        )
        for team in teams
        for pattern, dimensions in patterns
    ]
    nba_cases = [
        EvaluationCase(
            sport="nba",
            question="Which five-player units drove Detroit's net-rating change?",
            expected_tools=["compare_time_windows", "analyze_lineup_performance"],
            expected_dimensions=["players", "possessions", "net_rating", "returning_new_departed"],
        ),
        EvaluationCase(
            sport="nba",
            question="Did Boston improve through shot selection or shot making?",
            expected_tools=["compare_time_windows", "compare_shot_profiles", "rank_game_outliers"],
            expected_dimensions=["shot_zone", "attempt_share", "conversion", "game_variability"],
        ),
        EvaluationCase(
            sport="nba",
            question="How meaningful was this player's scoring change?",
            expected_tools=["compare_time_windows", "analyze_game_trends", "find_representative_possessions"],
            expected_dimensions=["games", "confidence_interval", "usage", "counterexample"],
        ),
        EvaluationCase(
            sport="nba",
            question="How did Denver's offense compare with the league after accounting for opponents?",
            expected_tools=["benchmark_against_league", "adjust_for_opponents"],
            expected_dimensions=["league_rank", "opponent_context", "offensive_rating"],
        ),
        EvaluationCase(
            sport="nba",
            question="Was Golden State worse on back-to-backs and in clutch time this season?",
            expected_tools=["compare_time_windows", "analyze_situational_split"],
            expected_dimensions=["rest", "clutch", "minimum_sample", "field_goal_attempts"],
        ),
        EvaluationCase(
            sport="nba",
            question="Did the Knicks' points per shot change because of where they shot or how well they shot?",
            expected_tools=["compare_shot_profiles", "decompose_metric_change"],
            expected_dimensions=["shot_mix_effect", "shot_conversion_effect", "zone_fg_pct", "free_throws_excluded"],
        ),
        EvaluationCase(
            sport="nba",
            question="How did Oklahoma City's defense change in opponent shooting, forced turnovers and defensive rebounding?",
            expected_tools=["compare_time_windows", "benchmark_against_league", "find_representative_possessions"],
            expected_dimensions=["opponent_effective_fg_pct", "forced_turnover_rate", "defensive_rebound_pct", "opponent_possessions"],
        ),
        EvaluationCase(
            sport="nba",
            question="Did this player's usage rise after the All-Star break, and did efficiency hold?",
            expected_tools=["compare_time_windows", "compare_player_usage", "analyze_game_trends"],
            expected_dimensions=["usage_rate", "true_shooting_pct", "appearances", "trend_pattern"],
        ),
        EvaluationCase(
            sport="nba",
            question="Which Warriors lineups performed best after the trade deadline?",
            expected_tools=["analyze_lineup_performance"],
            expected_dimensions=["rebuilt_lineups", "resolved_periods", "possessions", "net_rating"],
        ),
    ]
    mbb_cases = [
        EvaluationCase(
            sport="mbb",
            question="How did Duke's offense change from non-conference play to ACC play, and where does it rank in the ACC?",
            expected_tools=["compare_time_windows", "benchmark_against_league", "adjust_for_opponents"],
            expected_dimensions=["offensive_rating", "offensive_rating_conference_rank", "opponent_adjusted_offensive_rating"],
        ),
        EvaluationCase(
            sport="mbb",
            question="Did Houston get to the bonus more often in conference play, and did it make its one-and-one front ends?",
            expected_tools=["compare_time_windows", "analyze_game_trends"],
            expected_dimensions=["bonus_trips_per_game", "one_and_one_front_end_pct", "double_bonus_trips_per_game"],
        ),
        EvaluationCase(
            sport="mbb",
            question="Was this player in foul trouble more often in the NCAA tournament, and how many minutes did it cost?",
            expected_tools=["compare_time_windows", "analyze_game_trends"],
            expected_dimensions=["foul_trouble_game_pct", "foul_trouble_minutes_per_game", "fouls_per_40"],
        ),
        EvaluationCase(
            sport="mbb",
            question="Which Kentucky lineups had the best net rating, and what was the starters' plus-minus?",
            expected_tools=["analyze_lineup_performance", "compare_time_windows"],
            expected_dimensions=["net_rating", "possessions", "plus_minus_per_game"],
        ),
        EvaluationCase(
            sport="mbb",
            question="How did Duke's NET-style rank, quad 1 record and wins above bubble move from non-conference to ACC play, "
                     "and how far did it go in March?",
            expected_tools=["compare_time_windows"],
            expected_dimensions=["net_estimate_rank", "quad1_win_pct", "wab", "tournament_run_ncaa"],
        ),
        EvaluationCase(
            sport="mbb",
            question="How much of Duke's 2027 minutes came from returning players versus transfers, and did it play better?",
            expected_tools=["compare_time_windows"],
            expected_dimensions=["returning_minutes_pct", "transfer_minutes_pct", "net_rating"],
        ),
    ]
    return nfl_cases + nba_cases + mbb_cases
