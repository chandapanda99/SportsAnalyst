"""ESPN squad (team roster) positions: the listed position for every squad player.

Match lineups only carry the position a player started in; bench players are
labelled SUB. The squad roster lists each player's registered position, which
is the fallback when a player has no starting position.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from sports_analyst.datasets.optional import load_optional_module

logger = logging.getLogger(__name__)
ROSTER_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/{competition}/teams/{team_id}/roster?season={season}"


def roster_positions(raw: dict) -> dict[str, str]:
    """Map athlete ID to listed position abbreviation (G/D/M/F), skipping SUB and blanks."""
    athletes = []
    for item in raw.get("athletes") or []:
        # Some ESPN rosters group athletes ({"position": ..., "items": [...]}).
        athletes.extend(item.get("items") or [] if isinstance(item, dict) and "items" in item else [item])
    positions = {}
    for athlete in athletes:
        if not isinstance(athlete, dict) or not athlete.get("id"):
            continue
        position = athlete.get("position") or {}
        label = str((position.get("abbreviation") or position.get("displayName") or position.get("name") or "")
                    if isinstance(position, dict) else position).strip()
        if label and label.upper() != "SUB":
            positions[str(athlete["id"])] = label
    return positions


class SquadPositions:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir

    @staticmethod
    def _request(url: str) -> dict:
        from sports_analyst.analysis.research.state import ACTIVE_BUDGET, budget_json

        if ACTIVE_BUDGET.get() is not None:
            return budget_json(url)
        download = load_optional_module("sportsdataverse.dl_utils", "Soccer squad positions").download
        response = download(url=url, timeout=30, num_retries=2)
        if response is None:
            raise OSError("ESPN returned no squad roster")
        return response.json()

    def team(self, competition: str, season: int, source_season: int, team_id: str, refresh: bool = False) -> dict[str, str]:
        if not str(team_id).isdigit():
            return {}
        checkpoint = self.data_dir / competition / str(season) / "squads" / f"{team_id}.json"
        if checkpoint.exists() and not refresh:
            try:
                return roster_positions(json.loads(checkpoint.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        raw = self._request(ROSTER_URL.format(competition=competition, team_id=team_id, season=source_season))
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        temporary = checkpoint.with_suffix(".tmp")
        temporary.write_text(json.dumps(raw), encoding="utf-8")
        temporary.replace(checkpoint)
        return roster_positions(raw)

    def positions(self, competition: str, season: int, source_season: int, team_ids, refresh: bool = False) -> dict[str, str]:
        """Listed positions for every given team; a failed roster leaves its players blank."""
        found: dict[str, str] = {}
        for team_id in sorted({str(team) for team in team_ids if team}):
            try:
                found.update(self.team(competition, season, source_season, team_id, refresh))
            except Exception as error:  # noqa: BLE001 - optional enrichment never blocks a lineup sync
                logger.warning("soccer_squad_unavailable competition=%s season=%s team=%s error=%s",
                               competition, season, team_id, error)
        return found
