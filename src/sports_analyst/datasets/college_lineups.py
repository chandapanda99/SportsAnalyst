"""NCAA lineup stints re-keyed to ESPN games, teams and players.

SportsDataverse's NCAA lineup files name schools the NCAA way ("Southern Miss.") and players as "Last, First", with
NCAA contest ids. The rest of the college tab is keyed by ESPN ids, so each stint is mapped once at download time:
schools through SportsDataverse's NCAA-ESPN team crosswalk, players through its per-season player crosswalk (matched
on a name key that ignores order, accents and suffixes), and games through the ESPN schedule by local date and teams.
A stint keeps its five ESPN ids only when every player matched; otherwise ``group_id`` is null and the stint still
counts toward a matched player's plus-minus.
"""

from __future__ import annotations

import re
import unicodedata

import polars as pl

SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})
STINT_COLUMNS = ("stint_num", "duration_mins", "poss", "pts", "opp_poss", "opp_pts", "plus_minus", "fta", "opp_fta", "foul", "opp_foul")


def name_key(name: str | None) -> str | None:
    """Order-free player name key: "Cranford, Jr., Juan" and "Juan Cranford Jr." share one key."""
    if not name:
        return None
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().casefold()
    tokens = [token for token in re.sub(r"[^a-z0-9 ]+", " ", text.replace(",", " ")).split() if token not in SUFFIXES]
    return " ".join(sorted(tokens)) or None


def season_label(season: int) -> str:
    return f"{season - 1}-{str(season)[-2:]}"


def _team_map(teams: pl.DataFrame, season: int) -> pl.DataFrame:
    scoped = teams.filter(pl.col("season").cast(pl.String) == season_label(season))
    return (scoped.select(pl.col("ncaa_team").cast(pl.String), pl.col("ncaa_team_id").cast(pl.String),
                          pl.col("espn_team_id").cast(pl.String))
            .drop_nulls(["ncaa_team", "espn_team_id"]).unique("ncaa_team", keep="first"))


def _player_map(players: pl.DataFrame) -> pl.DataFrame:
    keyed = (players.drop_nulls(["espn_athlete_id"])
             .select(pl.col("ncaa_team_id").cast(pl.String), pl.col("ncaa_player_name").map_elements(name_key, return_dtype=pl.String)
                     .alias("_key"), pl.col("espn_athlete_id").cast(pl.Int64).cast(pl.String).alias("athlete_id")))
    # A key two players share on one roster is ambiguous; leave both unmatched rather than guess.
    return keyed.drop_nulls("_key").filter(pl.len().over(["ncaa_team_id", "_key"]) == 1)


def _game_map(schedule: pl.DataFrame) -> pl.DataFrame:
    if schedule.is_empty() or not {"game_id", "home_id", "away_id"} <= set(schedule.columns):
        return pl.DataFrame(schema={"_date": pl.String, "team_id": pl.String, "game_id": pl.String, "_opponent": pl.String})
    date = pl.col("game_date").cast(pl.String).str.slice(0, 10) if "game_date" in schedule.columns else pl.col("date").str.slice(0, 10)
    base = schedule.select(pl.col("game_id").cast(pl.String), date.alias("_date"), pl.col("home_id").cast(pl.String),
                           pl.col("away_id").cast(pl.String)).unique("game_id")
    return pl.concat([
        base.select("_date", pl.col("home_id").alias("team_id"), "game_id", pl.col("away_id").alias("_opponent")),
        base.select("_date", pl.col("away_id").alias("team_id"), "game_id", pl.col("home_id").alias("_opponent")),
    ])


def espn_stints(lineups: pl.DataFrame, teams: pl.DataFrame, players: pl.DataFrame, schedule: pl.DataFrame, season: int) -> pl.DataFrame:
    """One row per recorded stint of a Division I team, with ESPN game, team and player ids where they match."""
    team_map = _team_map(teams, season)
    player_map = _player_map(players)
    frame = (lineups.with_row_index("_stint")
             .join(team_map, left_on="team", right_on="ncaa_team", how="inner")
             .join(team_map.select(pl.col("ncaa_team").alias("opponent"), pl.col("espn_team_id").alias("opponent_team_id")),
                   on="opponent", how="left")
             .rename({"espn_team_id": "team_id"})
             .with_columns(pl.col("date").cast(pl.String).str.slice(0, 10).alias("_date")))
    for index in range(1, 6):
        frame = (frame.with_columns(pl.col(f"player_{index}").map_elements(name_key, return_dtype=pl.String).alias("_key"))
                 .join(player_map.rename({"athlete_id": f"athlete_id_{index}"}), on=["ncaa_team_id", "_key"], how="left")
                 .drop("_key"))
    # Games: the team's ESPN game on that local date, preferring the one against the recorded opponent. Hawaii and
    # other late tip-offs can fall on the next or previous calendar day in the other source, so those are tried last.
    games = _game_map(schedule)
    keys = frame.select("_stint", "_date", "team_id", "opponent_team_id")
    candidates = [
        keys.with_columns((pl.col("_date").str.to_date(strict=False) + pl.duration(days=shift)).cast(pl.String).alias("_date"),
                          pl.lit(abs(shift)).alias("_shift"))
        .join(games, on=["_date", "team_id"], how="inner")
        for shift in (0, -1, 1)
    ]
    matched = (pl.concat(candidates)
               .with_columns((pl.col("_opponent") == pl.col("opponent_team_id")).fill_null(False).alias("_same"))
               .filter((pl.col("_shift") == 0) | pl.col("_same"))
               .sort(["_stint", "_same", "_shift"], descending=[False, True, False]).unique("_stint", keep="first")
               .select("_stint", "game_id"))
    frame = frame.join(matched, on="_stint", how="left")
    ids = [f"athlete_id_{index}" for index in range(1, 6)]
    stints = [pl.col(column).alias(column) for column in STINT_COLUMNS if column in frame.columns]
    return (frame.with_columns(
        pl.concat_list(ids).list.drop_nulls().list.len().cast(pl.Int8).alias("matched_players"),
        pl.when(pl.all_horizontal(pl.col(ids).is_not_null()))
        .then(pl.concat_list(ids).list.sort().list.join("-")).otherwise(None).alias("group_id"),
        pl.concat_str([pl.col(f"player_{index}") for index in range(1, 6)], separator=" - ", ignore_nulls=True).alias("group_name"),
    ).select(
        pl.lit(season).cast(pl.Int32).alias("season"), "game_id", pl.col("contest_id").cast(pl.String).alias("ncaa_contest_id"),
        "_date", "team_id", "opponent_team_id", *ids, "group_id", "group_name", "matched_players", *stints,
    ).rename({"_date": "game_date", "duration_mins": "minutes"}))
