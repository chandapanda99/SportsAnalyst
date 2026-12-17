"""Projected NFL lineups for plays whose participation data is not published yet.

nflverse publishes participation (who was on the field for each snap) well after play-by-play. Until it lands,
the play tablet fills the slots no record names with players who were likely there: the team's depth-chart
starters as of kickoff, then players who logged snaps on that side of the ball in the game. Neither is confirmed
on the field for the play, and the tablet labels them that way.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl

from sports_analyst.models import LineupCandidate

# Depth-chart slot abbreviations (nflverse's timestamped format, 2025 on) -> the positions the tablet draws.
DEPTH_POSITIONS = {
    "LT": "LT", "LG": "LG", "C": "C", "RG": "RG", "RT": "RT", "QB": "QB", "RB": "RB", "FB": "FB", "TE": "TE",
    "WR": "WR", "LDE": "DE", "RDE": "DE", "LDT": "DT", "RDT": "DT", "NT": "NT", "WLB": "OLB", "SLB": "OLB",
    "MLB": "MLB", "LILB": "ILB", "RILB": "ILB", "LOLB": "OLB", "ROLB": "OLB", "LCB": "CB", "RCB": "CB",
    "NB": "NB", "SS": "SS", "FS": "FS",
}
OFFENSE_POSITIONS = {"LT", "LG", "C", "RG", "RT", "QB", "RB", "FB", "TE", "WR"}
# A depth chart older than this at kickoff no longer says who started; sync depth charts to refresh it.
MAX_DEPTH_CHART_AGE = timedelta(days=10)
EASTERN = ZoneInfo("America/New_York")


def _kickoff(schedules: pl.DataFrame | None, game_id: str) -> datetime | None:
    if schedules is None or schedules.is_empty() or not {"game_id", "gameday"} <= set(schedules.columns):
        return None
    rows = schedules.filter(pl.col("game_id") == game_id)
    if rows.is_empty():
        return None
    row = rows.row(0, named=True)
    try:
        day = datetime.strptime(str(row["gameday"]), "%Y-%m-%d")
        clock = datetime.strptime(str(row.get("gametime") or "23:59"), "%H:%M").time()
    except ValueError:
        return None
    return datetime.combine(day.date(), clock, tzinfo=EASTERN).astimezone(UTC)


def _snapshot_time(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class NFLLineupSources:
    """Depth charts, schedules and snap counts for one season, indexed for per-play lookups."""

    def __init__(
        self,
        depth_charts: pl.DataFrame | None = None,
        schedules: pl.DataFrame | None = None,
        snap_counts: pl.DataFrame | None = None,
        players: pl.DataFrame | None = None,
    ) -> None:
        self.schedules = schedules
        self.depth = (
            depth_charts
            if depth_charts is not None and {"dt", "team", "player_name", "pos_abb", "pos_slot", "pos_rank"} <= set(depth_charts.columns)
            else None
        )
        self.snaps = (
            snap_counts
            if snap_counts is not None and {"game_id", "team", "player", "position"} <= set(snap_counts.columns)
            else None
        )
        # Snap counts carry PFR ids; play-by-play credits carry GSIS ids.
        self.pfr_to_gsis: dict[str, str] = {}
        if players is not None and {"pfr_id", "gsis_id"} <= set(players.columns):
            for row in players.select("pfr_id", "gsis_id").drop_nulls().iter_rows():
                self.pfr_to_gsis[str(row[0])] = str(row[1])
        self._cache: dict[tuple[str, str], tuple[list[tuple[str, str, str | None]], datetime | None]] = {}

    @property
    def available(self) -> bool:
        return self.depth is not None or self.snaps is not None

    def _starters(self, game_id: str, team: str) -> tuple[list[tuple[str, str, str | None]], datetime | None]:
        """(name, position, gsis id) of each depth-chart slot's first player in the last snapshot before kickoff."""
        key = (game_id, team)
        if key in self._cache:
            return self._cache[key]
        result: tuple[list[tuple[str, str, str | None]], datetime | None] = ([], None)
        kickoff = _kickoff(self.schedules, game_id)
        if self.depth is not None and kickoff is not None:
            team_rows = self.depth.filter(pl.col("team") == team)
            snapshots = [
                (moment, value) for value in team_rows["dt"].drop_nulls().unique().to_list()
                if (moment := _snapshot_time(str(value))) is not None and moment <= kickoff
            ]
            if snapshots:
                taken, value = max(snapshots)
                if kickoff - taken <= MAX_DEPTH_CHART_AGE:
                    rows = (
                        team_rows.filter((pl.col("dt") == value) & pl.col("pos_abb").is_in(list(DEPTH_POSITIONS)))
                        .sort("pos_rank")
                        .unique(subset=["pos_grp", "pos_slot"] if "pos_grp" in team_rows.columns else ["pos_slot"], keep="first")
                        .sort("pos_slot")
                    )
                    starters = []
                    for row in rows.iter_rows(named=True):
                        starters.append((str(row["player_name"]), DEPTH_POSITIONS[str(row["pos_abb"])], row.get("gsis_id")))
                    result = (starters, taken)
        self._cache[key] = result
        return result

    def candidates(
        self, game_id: str, team: str | None, side: str, exclude_ids: set[str], exclude_names: set[str] = frozenset()
    ) -> tuple[list[LineupCandidate], list[str]]:
        """Lineup candidates for one side of a play, and the sources that supplied them."""
        if not team:
            return [], []
        offense = side == "offense"
        snap_column, share_column = ("offense_snaps", "offense_pct") if offense else ("defense_snaps", "defense_pct")
        played: list[tuple[str, str, str | None, float]] = []
        game_snaps = (
            self.snaps.filter((pl.col("game_id") == game_id) & (pl.col("team") == team)) if self.snaps is not None else None
        )
        if game_snaps is not None and not game_snaps.is_empty() and snap_column in game_snaps.columns:
            for row in game_snaps.iter_rows(named=True):
                if (row.get(snap_column) or 0) <= 0:
                    continue
                gsis = self.pfr_to_gsis.get(str(row.get("pfr_player_id") or ""))
                played.append((str(row["player"]), str(row["position"] or ""), gsis, float(row.get(share_column) or 0)))
            played.sort(key=lambda item: -item[3])
        snap_names = {name for name, *_ in played}
        snap_ids = {gsis for _, _, gsis, _ in played if gsis}
        starters, taken = self._starters(game_id, team)
        result: list[LineupCandidate] = []
        # Depth charts and snap counts spell some names differently (Cam / Cameron), so players match on ID first.
        seen: set[str] = set(exclude_names)
        seen_ids: set[str] = set(exclude_ids)
        for name, position, gsis in starters:
            if (position in OFFENSE_POSITIONS) != offense or (gsis and gsis in seen_ids) or name in seen:
                continue
            # When the game's snap counts are in, a listed starter who never took a snap here did not play.
            if played and not ((gsis and gsis in snap_ids) or name in snap_names):
                continue
            seen.add(name)
            if gsis:
                seen_ids.add(gsis)
            result.append(LineupCandidate(name=name, position=position, status="projected"))
        for name, position, gsis, share in played:
            if (gsis and gsis in seen_ids) or name in seen:
                continue
            seen.add(name)
            result.append(LineupCandidate(name=name, position=position, status="played", snap_share=round(share, 3)))
        sources = []
        if taken and any(item.status == "projected" for item in result):
            local = taken.astimezone(EASTERN)
            sources.append(f"depth chart of {local:%b} {local.day}, {local.year}")
        if any(item.status == "played" for item in result):
            sources.append("this game's snap counts")
        return result, sources
