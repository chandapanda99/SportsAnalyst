"""Per-game bonus and foul-trouble measures from ESPN college play-by-play.

ESPN marks each free-throw trip with a kind (shooting, bonus, and-one, technical) and each foul with the fouling team's
count for the half. A bonus trip is a 1-and-1 when the fouling team had committed the bonus count but not yet the double
bonus count (7 to 9 fouls in the men's game), and a double-bonus trip from the double-bonus count on. Nothing is
inferred when the count is missing: such a trip is a bonus trip of unknown kind.

Foul trouble is a player reaching two fewer fouls than the foul-out count in the first half (2 of 5), or one fewer in
any later period (4 of 5). The minutes sat are the game clock from the player's next substitution out until they come
back in, or until the period ends.
"""

from __future__ import annotations

import re
from typing import Any

import polars as pl

from sports_analyst.plugins.basketball import BasketballRules

BONUS_COLUMNS = ("bonus_trips", "one_and_one_trips", "one_and_one_front_end_made", "double_bonus_trips", "bonus_free_throw_points")
FOUL_TROUBLE_COLUMNS = ("foul_trouble_games", "foul_trouble_minutes_sat")
_CLOCK = re.compile(r"^(?:(\d+):)?(\d+(?:\.\d+)?)$")


def _ordered(pbp: pl.DataFrame) -> pl.DataFrame:
    order = next((column for column in ("order_index", "game_play_number", "sequence_number") if column in pbp.columns), None)
    keyed = pbp.with_columns(pl.col("game_id").cast(pl.String), pl.col("team_id").cast(pl.String))
    if order is None:
        return keyed.with_row_index("_order")
    return keyed.with_columns(pl.col(order).cast(pl.Float64, strict=False).alias("_order")).sort(["game_id", "_order"])


def _made(frame: pl.DataFrame) -> pl.Expr:
    if "scoring_play" in frame.columns:
        return pl.col("scoring_play").cast(pl.Boolean, strict=False).fill_null(False)
    return pl.col("text").cast(pl.String).str.contains(r"(?i)\bmakes\b").fill_null(False)


def bonus_trips(pbp: pl.DataFrame, rules: BasketballRules) -> pl.DataFrame:
    """Bonus free-throw trips each team earned per game, split into 1-and-1 and double-bonus trips."""
    needed = {"game_id", "team_id", "is_free_throw", "ft_trip_kind", "ft_trip_id", "is_foul", "team_fouls_period"}
    if pbp.is_empty() or not needed <= set(pbp.columns):
        return pl.DataFrame(schema={"game_id": pl.String, "team_id": pl.String, **{column: pl.Int64 for column in BONUS_COLUMNS}})
    frame = _ordered(pbp)
    foul = pl.col("is_foul").cast(pl.Boolean, strict=False).fill_null(False) & pl.col("team_fouls_period").is_not_null()
    frame = frame.with_columns(
        pl.when(foul).then(pl.col("team_fouls_period")).forward_fill().over("game_id").alias("_fouls"),
        pl.when(foul).then(pl.col("team_id")).forward_fill().over("game_id").alias("_fouling_team"),
        _made(frame).alias("_made"),
        pl.col("ft_number").cast(pl.Int64, strict=False).alias("_number") if "ft_number" in frame.columns else pl.lit(None).alias("_number"),
    )
    shots = frame.filter(pl.col("is_free_throw").cast(pl.Boolean, strict=False).fill_null(False)
                         & (pl.col("ft_trip_kind") == "bonus"))
    trips = (shots.group_by("game_id", "team_id", "ft_trip_id")
             .agg(pl.when(pl.col("_fouling_team") != pl.col("team_id")).then(pl.col("_fouls")).first().alias("_fouls"),
                  pl.col("_made").sort_by("_order").first().alias("_front_made"), pl.col("_made").sum().alias("_points")))
    double = rules.double_bonus_team_foul
    one_and_one = (pl.col("_fouls") >= rules.bonus_team_foul) & (pl.col("_fouls") < double) if rules.one_and_one else pl.lit(False)
    doubled = pl.col("_fouls") >= double if rules.one_and_one else pl.lit(False)  # without a one-and-one every trip is "bonus"
    return trips.group_by("game_id", "team_id").agg(
        pl.len().cast(pl.Int64).alias("bonus_trips"),
        one_and_one.fill_null(False).sum().cast(pl.Int64).alias("one_and_one_trips"),
        (one_and_one.fill_null(False) & pl.col("_front_made")).sum().cast(pl.Int64).alias("one_and_one_front_end_made"),
        doubled.fill_null(False).sum().cast(pl.Int64).alias("double_bonus_trips"),
        pl.col("_points").sum().cast(pl.Int64).alias("bonus_free_throw_points"),
    )


def _seconds(value: Any) -> float | None:
    match = _CLOCK.match(str(value or "").strip())
    if not match:
        return None
    return float(match.group(1) or 0) * 60 + float(match.group(2))


def foul_trouble(pbp: pl.DataFrame, rules: BasketballRules, game_ids: set[str] | None = None) -> pl.DataFrame:
    """Per player-game: whether foul trouble occurred and the game minutes the player then sat."""
    schema = {"game_id": pl.String, "athlete_id": pl.String, "foul_trouble_games": pl.Int64, "foul_trouble_minutes_sat": pl.Float64}
    needed = {"game_id", "type_text", "text", "athlete_id_1", "is_foul", "foul_player_id"}
    if pbp.is_empty() or not needed <= set(pbp.columns):
        return pl.DataFrame(schema=schema)
    period = "period_number" if "period_number" in pbp.columns else "period"
    clock = "clock_display_value" if "clock_display_value" in pbp.columns else "clock"
    frame = pbp.filter(pl.col("game_id").cast(pl.String).is_in(sorted(game_ids))) if game_ids else pbp
    substitution = pl.col("type_text").cast(pl.String) == "Substitution"
    frame = _ordered(frame).filter(pl.col("is_foul").cast(pl.Boolean, strict=False).fill_null(False) | substitution).select(
        "game_id", "_order", pl.col(period).cast(pl.Int64, strict=False).alias("_period"), pl.col(clock).alias("_clock"),
        pl.col("type_text"), pl.col("text").cast(pl.String), pl.col("athlete_id_1").cast(pl.Int64, strict=False).cast(pl.String),
        pl.col("foul_player_id").cast(pl.Int64, strict=False).cast(pl.String),
        pl.col("is_foul").cast(pl.Boolean, strict=False).fill_null(False))
    rows: list[dict[str, Any]] = []
    for game in frame.partition_by("game_id", maintain_order=True):
        fouls: dict[str, int] = {}
        flagged: dict[str, tuple[int, float | None]] = {}  # player -> (period, clock) of the foul that put them in trouble
        sitting: dict[str, tuple[int, float]] = {}  # player -> (period, clock) of the substitution out after that foul
        sat: dict[str, float] = {}
        troubled: set[str] = set()
        game_id = str(game[0, "game_id"])
        last_period = None
        for event in game.iter_rows(named=True):
            now = _seconds(event["_clock"])
            current = event["_period"] or 0
            if current != last_period:
                # A period ended: whoever was still sitting sat out the rest of it, and trouble is judged afresh.
                for player, (_period, start) in sitting.items():
                    sat[player] = sat.get(player, 0.0) + start / 60
                sitting.clear()
                flagged.clear()
                last_period = current
            if event["is_foul"] and event["foul_player_id"]:
                player = event["foul_player_id"]
                fouls[player] = fouls.get(player, 0) + 1
                if fouls[player] == rules.foul_out - (3 if current == 1 else 1):
                    flagged[player] = (current, now)
                    troubled.add(player)
                continue
            player = event["athlete_id_1"]
            if not player:
                continue
            text = event["text"].casefold()
            if "subbing out" in text and player in flagged and flagged[player][0] == current and player not in sitting:
                if now is not None:
                    sitting[player] = (current, now)
            elif "subbing in" in text and player in sitting:
                start_period, start = sitting.pop(player)
                if start_period == current and now is not None:
                    sat[player] = sat.get(player, 0.0) + max(0.0, start - now) / 60
                flagged.pop(player, None)
        for player, (_period, start) in sitting.items():
            sat[player] = sat.get(player, 0.0) + start / 60
        rows.extend({"game_id": game_id, "athlete_id": player, "foul_trouble_games": 1,
                     "foul_trouble_minutes_sat": round(sat.get(player, 0.0), 2)} for player in troubled)
    return pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)


EVENT_STATE_FIELDS = ("home_team_fouls", "away_team_fouls", "home_bonus", "away_bonus", "player_fouls", "player_fouled_out")


def _bonus(opponent_fouls: int | None, rules: BasketballRules) -> str | None:
    """The free-throw state the shooting team is in, from the other team's fouls this half."""
    if opponent_fouls is None:
        return None
    if rules.double_bonus_team_foul is not None and opponent_fouls >= rules.double_bonus_team_foul:
        return "double_bonus"
    if opponent_fouls >= rules.bonus_team_foul:
        return "one_and_one" if rules.one_and_one else "bonus"
    return None


def event_states(pbp: pl.DataFrame, rules: BasketballRules) -> dict[tuple[str, int], dict[str, Any]]:
    """Team fouls, bonus state and the event player's fouls after each recorded event, keyed by (game_id, play_id).

    Team fouls follow ESPN's count for the fouling team, which runs for the half (quarter for women) and carries into overtime. A team has
    no count until its first recorded foul of the half (shown as 0). Player fouls count every foul ESPN credits to the
    player so far; the foul-out flag uses the league's foul limit.
    """
    if pbp.is_empty() or not {"game_id", "play_id", "home_team_id", "away_team_id"} <= set(pbp.columns):
        return {}
    columns = {"period": None, "team_id": None, "is_foul": False, "foul_player_id": None, "team_fouls_period": None,
               "athlete_id_1": None}
    frame = _ordered(pbp.with_columns(*(pl.lit(default).alias(name) for name, default in columns.items()
                                        if name not in pbp.columns)))
    frame = frame.with_columns(pl.col("play_id").cast(pl.Float64, strict=False).alias("_play"))
    states: dict[tuple[str, int], dict[str, Any]] = {}
    game = None
    for event in frame.select("game_id", "_play", "period", "team_id", "is_foul", "foul_player_id", "team_fouls_period",
                              "athlete_id_1", "home_team_id", "away_team_id").iter_rows(named=True):
        if event["game_id"] != game:
            game, fouls, team_fouls, block = event["game_id"], {}, {}, None
        if event["_play"] is None:
            continue
        period = int(event["period"] or 0)
        current = min(period, rules.regulation_periods)  # overtime carries the last regulation period's team fouls
        if current != block:
            team_fouls = {}
            block = current
        home, away = str(event["home_team_id"] or ""), str(event["away_team_id"] or "")
        player = str(event["athlete_id_1"] or "") or None
        if event["is_foul"]:
            team = str(event["team_id"] or "")
            recorded = event["team_fouls_period"]
            if team:
                team_fouls[team] = int(recorded) if recorded is not None else team_fouls.get(team, 0) + 1
            player = str(event["foul_player_id"] or "") or player
            if event["foul_player_id"]:
                fouls[player] = fouls.get(player, 0) + 1
        home_fouls, away_fouls = team_fouls.get(home, 0), team_fouls.get(away, 0)
        count = fouls.get(player, 0) if player else None
        states[(str(game), int(event["_play"]))] = {
            "home_team_fouls": home_fouls, "away_team_fouls": away_fouls,
            "home_bonus": _bonus(away_fouls, rules), "away_bonus": _bonus(home_fouls, rules),
            "player_fouls": count, "player_fouled_out": count >= rules.foul_out if count is not None else None,
        }
    return states
