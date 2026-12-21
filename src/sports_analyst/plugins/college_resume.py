"""Season résumé, tournament runs and roster continuity for college basketball, from the national league files.

Everything here is computed from the ESPN schedules and box scores the tab already keeps for every Division I team, with
SportsDataverse's college-season tools:

- Résumé (``season_resume``): opponent-adjusted offense, defense and margin, a NET-style rank, strength of schedule,
  wins above bubble, quad records and RPI. It is rebuilt as of the day after each window's last game, so a window
  ending after non-conference play is rated on the games played by then, not on the whole season.
- Tournament runs (``tournament_run_games``): each team's conference tournament and national postseason games, the
  round reached and the result.
- Roster continuity: the share of a season's minutes played by players back from the team's previous season, by
  players who played for another team that season (transfers), and by players new to the box scores.
"""
from __future__ import annotations

import datetime as dt
from typing import Any

import polars as pl

from sports_analyst.datasets.optional import load_optional_module

RESUME_METRICS: dict[str, tuple[str, str, bool]] = {
    # metric: (label, unit, higher is better)
    "net_estimate_rank": ("NET-style rank", "rank among Division I", False),
    "adj_em": ("Adjusted efficiency margin", "points per 100 possessions vs an average team", True),
    "adj_em_rank": ("Adjusted efficiency margin rank", "rank among Division I", False),
    "adj_o": ("Adjusted offensive efficiency", "points per 100 possessions", True),
    "adj_d": ("Adjusted defensive efficiency", "points allowed per 100 possessions", False),
    "sos_rank": ("Strength of schedule rank", "rank among Division I", False),
    "wab": ("Wins above bubble", "wins", True),
    "wab_rank": ("Wins above bubble rank", "rank among Division I", False),
    "rpi_rank": ("RPI rank", "rank among Division I", False),
    "quad1_win_pct": ("Quad 1 win percentage", "share of Quad 1 games won", True),
}
TOURNAMENT_KINDS = {"ncaa": "NCAA tournament", "conference": "Conference tournament", "postseason": "Other postseason"}


def _season_tools(league: str):
    # One module serves both leagues; season_resume takes league="mens" or "womens".
    return load_optional_module("sportsdataverse.mbb.mbb_college_season", "College basketball résumé")


def _frame_key(frame: pl.DataFrame) -> tuple[int, int, str]:
    return frame.height, len(frame.columns), str(frame.head(1).rows()) + str(frame.tail(1).rows())


_CACHE: dict[tuple, pl.DataFrame] = {}


def season_resume_as_of(schedule: pl.DataFrame, team_box: pl.DataFrame, as_of: dt.date | None, league: str = "mbb") -> pl.DataFrame:
    """Every Division I team's résumé from the games played before ``as_of`` (all completed games when ``None``)."""
    if schedule.is_empty() or team_box.is_empty():
        return pl.DataFrame()
    key = ("resume", league, as_of, _frame_key(schedule), _frame_key(team_box))
    if key not in _CACHE:
        tools = _season_tools(league)
        normalized = tools.normalize_college_schedule(schedule)
        teams = tools.college_teams(normalized)
        played, _ = tools.split_season(normalized, as_of)
        resume = tools.season_resume(played, team_box, teams, league="mens" if league == "mbb" else "womens", as_of_date=as_of)
        _CACHE[key] = resume.with_columns(pl.col("team_id").cast(pl.String))
        if len(_CACHE) > 32:
            _CACHE.pop(next(iter(_CACHE)))
    return _CACHE[key]


def resume_row(resume: pl.DataFrame, team: str) -> dict[str, Any] | None:
    if resume.is_empty():
        return None
    rows = resume.filter(pl.col("team_id") == str(team)).to_dicts()
    if not rows:
        return None
    row = rows[0]
    quad1 = (row.get("quad1_w") or 0) + (row.get("quad1_l") or 0)
    row["quad1_win_pct"] = (row["quad1_w"] / quad1) if quad1 else None
    row["teams"] = resume.height
    return row


def window_end(schedule: pl.DataFrame, game_ids: set[str], team: str) -> dt.date | None:
    """The day after the team's last game in the window; résumés use only the games before it."""
    if schedule.is_empty() or "game_id" not in schedule.columns or "game_date" not in schedule.columns:
        return None
    frame = schedule.with_columns(pl.col("game_id").cast(pl.String))
    if game_ids:
        frame = frame.filter(pl.col("game_id").is_in(sorted(game_ids)))
    sides = [column for column in ("home_id", "away_id", "home_team_id", "away_team_id") if column in frame.columns]
    if sides:
        frame = frame.filter(pl.any_horizontal(pl.col(column).cast(pl.String) == str(team) for column in sides))
    if "status_type_completed" in frame.columns:
        frame = frame.filter(pl.col("status_type_completed").cast(pl.Boolean, strict=False).fill_null(True))
    dates = frame.get_column("game_date").cast(pl.Date, strict=False).drop_nulls()
    return dates.max() + dt.timedelta(days=1) if len(dates) else None


_ACRONYMS = {"ACC", "SEC", "NIT", "CBI", "CIT", "NCAA", "WAC", "MAC", "AAC", "CAA", "SWAC", "MEAC", "-"}


def round_label(value: Any) -> str:
    """Readable round name: older ESPN files are upper case ("MIDWEST REGION - ELITE 8") or blank."""
    text = str(value or "").strip()
    if not text:
        return "round not recorded"
    if text.isupper():
        text = " ".join(word if word in _ACRONYMS or any(ch.isdigit() for ch in word) else word.capitalize() for word in text.split(" "))
    return text


def tournament_runs(schedule: pl.DataFrame, team: str) -> list[dict[str, Any]]:
    """The team's tournament runs that season: kind, name, last round reached, record and result."""
    if schedule.is_empty():
        return []
    core = load_optional_module("sportsdataverse._common.tournament_runs", "College basketball tournament runs")
    key = ("runs", _frame_key(schedule))
    if key not in _CACHE:
        _CACHE[key] = core.tournament_run_games(schedule).with_columns(pl.col("team_id").cast(pl.String))
    games = _CACHE[key].filter(pl.col("team_id") == str(team)).sort("game_date", "game_number")
    runs = []
    for run in games.partition_by("run_id", maintain_order=True):
        last = run.row(-1, named=True)
        runs.append({
            "kind": last.get("tournament_kind"), "name": last.get("tournament_name"),
            "last_round": round_label(last.get("round_name")), "wins": last.get("wins"), "losses": last.get("losses"),
            "result": last.get("run_result"), "games": run.height,
            "last_opponent": last.get("opponent_display_name"),
            "last_score": f"{last.get('team_score')}-{last.get('opponent_score')}" if last.get("team_score") is not None else None,
        })
    return runs


def roster_continuity(current: pl.DataFrame, previous: pl.DataFrame, team: str) -> dict[str, Any] | None:
    """Minute shares this season from returning players, transfers in, and players new to Division I box scores.

    Also lists the players who left: last season's minutes for this team by players who did not play for it this season.
    """
    needed = {"athlete_id", "team_id", "minutes"}
    if current.is_empty() or previous.is_empty() or not needed <= set(current.columns) or not needed <= set(previous.columns):
        return None

    def minutes(frame: pl.DataFrame) -> pl.DataFrame:
        names = [pl.col(column) for column in ("athlete_display_name", "player_name", "display_name") if column in frame.columns]
        teams = [pl.col(column) for column in ("team_display_name", "team_location", "team_name") if column in frame.columns]
        return (frame.with_columns(pl.col("athlete_id").cast(pl.String), pl.col("team_id").cast(pl.String).str.replace(r"\.0$", ""),
                                   pl.col("minutes").cast(pl.Float64, strict=False).fill_null(0),
                                   (pl.coalesce(names) if names else pl.lit(None, pl.String)).alias("name"),
                                   (pl.coalesce(teams) if teams else pl.lit(None, pl.String)).alias("team_name"))
                .group_by("athlete_id", "team_id")
                .agg(pl.col("minutes").sum(), pl.col("name").drop_nulls().last(), pl.col("team_name").drop_nulls().last()))

    now, before = minutes(current), minutes(previous)
    mine = now.filter((pl.col("team_id") == str(team)) & (pl.col("minutes") > 0))
    total = mine["minutes"].sum()
    if not total:
        return None
    last_team = before.sort("minutes").group_by("athlete_id").agg(pl.col("team_id").last().alias("previous_team"),
                                                                  pl.col("team_name").last().alias("previous_team_name"),
                                                                  pl.col("minutes").sum().alias("previous_minutes"))
    joined = mine.join(last_team, on="athlete_id", how="left")
    stayed = before.filter(pl.col("team_id") == str(team)).select("athlete_id")
    joined = joined.with_columns(
        pl.when(pl.col("athlete_id").is_in(stayed["athlete_id"].implode())).then(pl.lit("returning"))
        .when(pl.col("previous_team").is_not_null()).then(pl.lit("transfer"))
        .otherwise(pl.lit("new")).alias("status"))
    share = {status: joined.filter(pl.col("status") == status)["minutes"].sum() / total for status in ("returning", "transfer", "new")}
    former = before.filter((pl.col("team_id") == str(team)) & (pl.col("minutes") > 0))
    former_total = former["minutes"].sum()
    departed = former.join(mine.select("athlete_id"), on="athlete_id", how="anti")
    transfers = (joined.filter(pl.col("status") == "transfer").sort("minutes", descending=True).head(5)
                 .select("name", "previous_team", "previous_team_name", "minutes").to_dicts())
    return {
        "returning_minutes_pct": share["returning"], "transfer_minutes_pct": share["transfer"], "new_minutes_pct": share["new"],
        "departed_minutes_pct": departed["minutes"].sum() / former_total if former_total else None,
        "players": mine.height, "returning_players": joined.filter(pl.col("status") == "returning").height,
        "transfer_players": joined.filter(pl.col("status") == "transfer").height,
        "top_transfers": [{**row, "minutes": round(row["minutes"], 1)} for row in transfers],
        "top_departures": [{"name": row["name"], "minutes": round(row["minutes"], 1)}
                           for row in departed.sort("minutes", descending=True).head(5).to_dicts()],
    }
