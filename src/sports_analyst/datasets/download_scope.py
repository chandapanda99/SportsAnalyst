"""Season-aware team and conference discovery for per-team detail downloads (college football and soccer).

League-tier packages always download for the whole league (datasets/tiers.py). Only sports whose detail source serves
one game at a time offer a team or conference choice; whole-league season files are never split into team copies.
"""
from __future__ import annotations

import time
from functools import lru_cache
from pathlib import Path

import polars as pl

from sports_analyst.datasets.optional import load_optional_module
from sports_analyst.datasets.tiers import tiers
from sports_analyst.models import DatasetManifest

# College football's national group file also lists Division II and III; downloads cover FBS and FCS schools.
CFB_SUBDIVISIONS = {"cfb:fbs", "cfb:fcs"}


def canonical_team(sport, value):
    """Per-team downloads (college football and soccer) use numeric ESPN team ids."""
    token = str(value or "").strip()
    return token if token.isdigit() and len(token) <= 16 else None


@lru_cache(maxsize=64)
def _catalog(sport, season, competition, refresh_bucket):
    module = load_optional_module(f"sportsdataverse.{sport}", "Download scope discovery")
    if sport == "soccer":
        from sports_analyst.datasets.soccer.catalog import SOCCER_COMPETITIONS

        if competition not in SOCCER_COMPETITIONS:
            raise ValueError("Select a supported soccer competition")
        provider_season = season - int(not SOCCER_COMPETITIONS[competition][1])
        raw = module.espn_soccer_standings(league=competition, season=provider_season,
                                          return_parsed=False, timeout=20, num_retries=1)
        recorded_season = (raw.get("season") or {}).get("year")
        if recorded_season is not None and int(recorded_season) != provider_season:
            raise ValueError("Standings did not return the requested season; historical membership is unverified")
        teams, groups = {}, {}

        def walk(node, parent=None, depth=0):
            if depth > 5:
                raise ValueError("Unsupported standings hierarchy")
            name = str(node.get("name") or node.get("abbreviation") or "")
            identity = str(node.get("id") or node.get("abbreviation") or name)
            entries = (node.get("standings") or {}).get("entries", [])
            group = identity if parent is not None and entries else None
            if group:
                groups[group] = {"value": group, "label": name or identity}
            for entry in entries:
                team = entry.get("team") or {}
                if str(team.get("id", "")).isdigit():
                    teams[str(team["id"])] = {"value": str(team["id"]), "label": team.get("displayName") or team["id"],
                                               "conference_id": group, "division_id": None}
            for child in node.get("children", []):
                walk(child, identity, depth + 1)

        walk(raw)
        if not teams:
            raise ValueError("No season-specific soccer standings are available; try another season or download the competition")
        if len(groups) < 2:
            groups = {}
            for team in teams.values():
                team["conference_id"] = None
        return {"teams": sorted(teams.values(), key=lambda row: row["label"]), "conferences": list(groups.values()), "divisions": []}
    members = getattr(module, f"load_{sport}_team_group_seasons")([season], return_as_pandas=False)
    groups = getattr(module, f"load_{sport}_group_seasons")(return_as_pandas=False)
    members = members.filter(pl.col("season") == season)
    groups = groups.filter(pl.col("season") == season)
    if sport == "cfb":
        conferences = set(groups.filter((pl.col("level") == "conference")
                                        & pl.col("parent_group_id").is_in(list(CFB_SUBDIVISIONS)))["group_id"].to_list())
        members = members.filter(pl.col("conference_id").is_in(list(conferences)))
    teams = []
    for row in members.iter_rows(named=True):
        identity = canonical_team(sport, row["team_id"])
        if identity:
            teams.append({"value": identity, "label": row.get("team_name") or identity,
                          "conference_id": row.get("conference_id"), "division_id": row.get("division_id")})
    if not teams:
        raise ValueError("No verified team memberships are published for this season")
    return {"teams": sorted(teams, key=lambda row: row["label"]), **{
        level + "s": [{"value": row["group_id"], "label": row.get("name") or row["group_id"],
                       "parent_id": row.get("parent_group_id")} for row in groups.iter_rows(named=True)
                      if row["level"] == level and any(team.get(level + "_id") == row["group_id"] for team in teams)]
        for level in ("conference", "division")}}


def download_catalog(sport, season, competition=None):
    if sport not in {"soccer", "cfb"} or not 1920 <= season <= 2100:
        raise ValueError("Team and conference choices exist only where game details download per team")
    return {"sport": sport, "season": season, "competition": competition,
            **_catalog(sport, season, competition, int(time.time() // 3600))}


def resolve_download_teams(sport, seasons, competition=None, team_ids=None, conference_id=None, division_id=None):
    if sum(bool(value) for value in (team_ids, conference_id, division_id)) > 1:
        raise ValueError("Choose one download scope: teams, conference, or division")
    if not any((team_ids, conference_id, division_id)):
        return None
    if not tiers(sport).scoped:
        raise ValueError("This sport's downloads always cover the whole league; its game detail is one file per season")
    result = {}
    for season in sorted(set(seasons)):
        if team_ids:
            teams = [canonical_team(sport, identity) for identity in team_ids]
            if not all(teams):
                raise ValueError("Select valid source team identifiers")
            # Explicit team selection is independent of discovery availability.
        else:
            catalog = download_catalog(sport, season, competition)
            field, value = ("division_id", division_id) if division_id else ("conference_id", conference_id)
            teams = [row["value"] for row in catalog["teams"] if row.get(field) == value]
            if not teams:
                raise ValueError(f"The selected group has no verified members in {season}; select another season or group")
        result[season] = sorted(set(teams))
    if sum(map(len, result.values())) > 1000:
        raise ValueError("Choose at most 1,000 team-season selections per download")
    return result


def adopt_cached_league_file(app, sport, season, dataset):
    """Register a whole-league season file that an earlier team-scoped download fetched but never published.

    NFL and NBA team downloads used to cache the full source file beside a team-only copy. Analyses now read the whole
    league, so that cached file is reused instead of downloaded again. Returns the manifest, or None.
    """
    connector = app.connectors[sport]
    root = connector.settings.raw_dir if sport == "nfl" else connector.data_dir
    receipt = root / ".scoped-sources" / str(season) / f"{dataset}.json"
    if not receipt.exists():
        return None
    from sports_analyst.application.preparation import current_season, reusable

    try:
        cached = DatasetManifest.model_validate_json(receipt.read_text(encoding="utf-8"))
        if cached.partition_key is not None or not Path(cached.local_path).exists() \
                or not reusable(cached, current_season(sport, None)):
            return None
        connector.load(cached)  # Verify source integrity before reuse.
    except (OSError, ValueError):
        return None
    app.store.save_manifest(cached)
    return cached
