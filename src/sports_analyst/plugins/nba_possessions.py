"""Possession outcomes estimated from the order of ESPN play-by-play events.

ESPN play-by-play has no possession id. A possession here ends on a made field goal (and-one free
throws stay with it), a made final free throw, a turnover, a defensive rebound or the end of a
period, and the next possession belongs to the next team to shoot, turn the ball over or rebound
on offense. Transition means the possession began on a live ball (a defensive rebound or a steal)
and produced its first shot, turnover or score within ``TRANSITION_SECONDS`` of the change of
possession. Second chance means the possession included an offensive rebound. These are
estimates from recorded events, not an official possession log.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import polars as pl

from sports_analyst.plugins.nba_context import _canonical, _clock_seconds

TRANSITION_SECONDS = 8.0
OUTCOME_METRICS = {
    "possession_score_rate": ("Possessions ending in a score", "rate"),
    "possession_turnover_rate": ("Possessions ending in a turnover", "rate"),
    "transition_possession_rate": ("Transition possessions", "rate"),
    "second_chance_possession_rate": ("Possessions with a second chance", "rate"),
    "points_per_possession": ("Points per possession", "points per possession"),
}
FINAL_FREE_THROW = re.compile(r"(\d)\s+of\s+(\d)", re.IGNORECASE)


@dataclass
class _Possession:
    team: str
    period: int | None
    start_seconds: float | None
    live_start: bool
    points: float = 0.0
    turnover: bool = False
    offensive_rebound: bool = False
    first_action_seconds: float | None = None
    actions: int = 0
    closed_on_made_shot: bool = False
    close_clock: Any = None
    extra: dict[str, Any] = field(default_factory=dict)

    def act(self, seconds: float | None) -> None:
        self.actions += 1
        if self.first_action_seconds is None:
            self.first_action_seconds = seconds

    @property
    def transition(self) -> bool:
        if not self.live_start or self.start_seconds is None or self.first_action_seconds is None:
            return False
        return 0 <= self.start_seconds - self.first_action_seconds <= TRANSITION_SECONDS


def _ordered_events(pbp: pl.DataFrame, game_ids: set[str]) -> pl.DataFrame:
    frame = pbp.filter(pl.col("game_id").cast(pl.String).is_in(sorted(game_ids)))
    if frame.is_empty():
        return frame
    columns = set(frame.columns)
    text = pl.col("description" if "description" in columns else "text").cast(pl.String).fill_null("")
    kind = pl.col("type_text").cast(pl.String).fill_null("") if "type_text" in columns else pl.lit("")
    order = pl.col("play_id").cast(pl.Int64, strict=False) if "play_id" in columns else pl.lit(None, pl.Int64)
    frame = frame.with_row_index("_row").with_columns(
        pl.col("game_id").cast(pl.String).alias("_game"),
        text.alias("_text"), kind.alias("_kind"), order.alias("_order"),
        (pl.col("period").cast(pl.Int64, strict=False) if "period" in columns else pl.lit(None, pl.Int64)).alias("_period"),
        _clock_seconds(frame).alias("_remaining"),
    )
    return frame.sort(["_game", "_period", "_order", "_row"], nulls_last=True)


def _classify(row: dict[str, Any]) -> str | None:
    kind, text = row["_kind"], row["_text"]
    lowered = f"{kind} {text}".lower()
    if re.search(r"\bend (?:of )?(?:the )?(?:period|quarter|game|\d)", lowered) or kind.lower().startswith("end "):
        return "end"
    if "free throw" in lowered:
        return None if "technical" in lowered else "free_throw"
    if "turnover" in lowered and "no turnover" not in lowered:
        return "turnover"
    if "rebound" in lowered:
        return "offensive_rebound" if "offensive" in lowered else "defensive_rebound"
    shooting = row.get("shooting_play")
    if shooting is True or (shooting is None and re.search(r"\b(?:makes|misses)\b", lowered)):
        return "field_goal"
    return None


def _made(row: dict[str, Any]) -> bool:
    if row.get("scoring_play") is not None:
        return bool(row["scoring_play"])
    return bool(re.search(r"\bmakes\b", row["_text"], re.IGNORECASE))


def _points(row: dict[str, Any], free_throw: bool) -> float:
    value = row.get("score_value")
    try:
        if value is not None:
            return float(value)
    except (TypeError, ValueError):
        pass
    if free_throw:
        return 1.0
    return 3.0 if re.search(r"three point|3-pt", row["_text"], re.IGNORECASE) else 2.0


def game_possessions(events: pl.DataFrame) -> list[_Possession]:
    """Possessions for both teams in one game's ordered events."""
    possessions: list[_Possession] = []
    current: _Possession | None = None
    pending: tuple[bool, float | None, int | None] = (False, None, None)  # live start, seconds, period
    last_closed: _Possession | None = None

    def close(possession: _Possession | None, live: bool, row: dict[str, Any] | None) -> None:
        nonlocal current, pending, last_closed
        if possession is not None and possession.actions:
            possessions.append(possession)
            last_closed = possession
        current = None
        pending = (live, row["_remaining"] if row else None, row["_period"] if row else None)

    def open_for(team: str, row: dict[str, Any]) -> _Possession:
        nonlocal current
        live, seconds, period = pending
        same_period = period == row["_period"]
        current = _Possession(team=team, period=row["_period"], start_seconds=seconds if same_period else None,
                              live_start=live and same_period)
        return current

    for row in events.iter_rows(named=True):
        event = _classify(row)
        if event is None:
            continue
        if event == "end":
            close(current, False, None)
            last_closed = None
            continue
        team = _canonical(row.get("team_abbreviation")) or (str(row.get("team_abbreviation") or "") or None)
        if team is None:
            continue
        if event == "defensive_rebound":
            if current is not None and current.team != team:
                close(current, "team" not in f"{row['_kind']} {row['_text']}".lower(), row)
            elif current is None:
                pending = (False, row["_remaining"], row["_period"])
            continue
        if event == "free_throw" and current is None and last_closed is not None and last_closed.team == team \
                and last_closed.closed_on_made_shot and last_closed.period == row["_period"] \
                and last_closed.close_clock == row["_remaining"]:
            # An and-one free throw belongs to the possession that scored the basket.
            if _made(row):
                last_closed.points += _points(row, True)
            continue
        if current is None or current.team != team:
            if current is not None:
                close(current, False, row)
            current = open_for(team, row)
        possession = current
        if event == "offensive_rebound":
            possession.offensive_rebound = True
            continue
        possession.act(row["_remaining"])
        if event == "turnover":
            possession.turnover = True
            close(possession, "steal" in row["_text"].lower(), row)
        elif event == "field_goal" and _made(row):
            possession.points += _points(row, False)
            possession.closed_on_made_shot, possession.close_clock = True, row["_remaining"]
            close(possession, False, row)
        elif event == "free_throw":
            if _made(row):
                possession.points += _points(row, True)
            match = FINAL_FREE_THROW.search(row["_text"]) or FINAL_FREE_THROW.search(row["_kind"])
            if match and match.group(1) == match.group(2) and _made(row):
                close(possession, False, row)
    close(current, False, None)
    return possessions


def possession_outcomes(pbp: pl.DataFrame, game_ids: set[str], team: str, side: str = "offense") -> dict[str, Any] | None:
    """Outcome shares for one team's possessions (``side="defense"``: its opponents' possessions)."""
    if pbp.is_empty() or "game_id" not in pbp.columns or not game_ids:
        return None
    target = _canonical(team) or str(team).upper()
    events = _ordered_events(pbp, game_ids)
    selected: list[_Possession] = []
    games = 0
    for game in events.partition_by("_game", maintain_order=True):
        teams = {_canonical(value) for value in game.get_column("team_abbreviation").drop_nulls().unique().to_list()} \
            if "team_abbreviation" in game.columns else set()
        if target not in teams:
            continue
        games += 1
        selected.extend(item for item in game_possessions(game) if (item.team == target) == (side == "offense"))
    if not selected:
        return None
    count = len(selected)
    return {
        "possessions": count,
        "games": games,
        "possession_score_rate": sum(item.points > 0 for item in selected) / count,
        "possession_turnover_rate": sum(item.turnover for item in selected) / count,
        "transition_possession_rate": sum(item.transition for item in selected) / count,
        "second_chance_possession_rate": sum(item.offensive_rebound for item in selected) / count,
        "points_per_possession": sum(item.points for item in selected) / count,
    }
