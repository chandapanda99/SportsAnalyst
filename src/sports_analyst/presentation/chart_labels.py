"""Plain-language period names, axis titles and reading notes for report charts.

Charts store what was measured. This step names it when a report is shown or exported, so saved reports
read the same way as new ones and stored specifications stay untouched.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

FIELD_TITLES = {"window": "Period", "week": "Week", "season": "Season", "season_label": "Season", "zone": "Shot zone", "phase": "Category",
                "part": "Zone and part", "status": "Lineup status", "game": "Game number", "opponent": "Opponent", "share": "Share of attempts",
                "contribution": "Contribution", "metric": "Metric", "series": "Metric"}
SEASON_TITLE = re.compile(r"^(?:NBA|(?:women's )?college basketball|College-football) season-by-season comparison$", re.IGNORECASE)
ENDPOINT_TITLE = re.compile(r"^(?:NBA|(?:women's )?college basketball) range endpoints$", re.IGNORECASE)
PLAIN_METRIC_TITLE = re.compile(r"^(?:Soccer|College-football) metric comparison$")
METRIC_TITLE = re.compile(r"^(Game-by-game|Season-by-season|Weekly) ([A-Z][a-z]+)(?=[\s-]|$)")


def _day(value: Any) -> str:
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value or "")
    return f"{day:%b} {day.day}, {day.year}"


def _season(run: Any, season: int) -> str:
    from sports_analyst.application.head_to_head import season_label
    from sports_analyst.plugins.basketball import BASKETBALL_SPORTS

    return f"{season - 1}–{str(season)[-2:]}" if run.sport in BASKETBALL_SPORTS else season_label(run, season)


def period_names(run: Any) -> tuple[str, str] | None:
    """The two compared periods as a reader would name them, or None when two subjects are compared instead."""
    scope = getattr(run, "scope", None)
    if scope is None or getattr(run, "comparison_subject", None) is not None or scope.comparison_design == "head_to_head":
        return None

    def name(window: Any) -> str:
        if window.start_date or window.end_date:
            return f"{_day(window.start_date) or 'Season start'} to {_day(window.end_date) or 'season end'}"
        label = _season(run, window.season)
        if window.segment and window.segment != "full_season":
            return f"{label} {window.segment.replace('_', ' ')}"
        if scope.comparison_design != "full_seasons" and window.weeks != (1, 22):
            return f"{label} weeks {window.weeks[0]}–{window.weeks[1]}"
        return label

    first, second = name(scope.baseline), name(scope.comparison)
    return (first, second) if first != second else (f"{first} (baseline)", f"{second} (comparison)")


def _rename(node: Any, names: dict[str, str]) -> Any:
    if isinstance(node, dict):
        return {key: _rename(value, names) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        return [_rename(value, names) for value in node]
    return names.get(node, node) if isinstance(node, str) else node


def _title(title: str, periods: tuple[str, str] | None) -> str:
    if SEASON_TITLE.match(title):
        return "Every selected metric, season by season"
    if periods and ENDPOINT_TITLE.match(title):
        return f"Selected metrics: {periods[0]} vs {periods[1]}"
    if periods and PLAIN_METRIC_TITLE.match(title):
        return f"Selected metrics: {periods[0]} vs {periods[1]}"
    title = title.replace("Supplemental published", "Other published")
    # Sentence case, without touching acronyms such as EPA, CPOE or xG.
    title = METRIC_TITLE.sub(lambda match: f"{match[1]} {match[2].lower()}", title)
    return title[:1].upper() + title[1:]


def _axis_title(definition: Any) -> str:
    if not isinstance(definition, dict):
        return ""
    return definition.get("title") or (definition.get("axis") or {}).get("title") or ""


def _fill_titles(encoding: dict[str, Any], measure: str) -> None:
    titles = {**FIELD_TITLES, **({"value": measure} if measure else {})}
    for channel in ("x", "y"):
        definition = encoding.get(channel)
        if (isinstance(definition, dict) and "title" not in definition and "title" not in (definition.get("axis") or {})
                and definition.get("field") in titles):
            definition["title"] = titles[definition["field"]]
    for item in encoding.get("tooltip") or []:
        if isinstance(item, dict) and not item.get("title") and item.get("field") in titles:
            item["title"] = titles[item["field"]]


def _game_chart(specification: dict[str, Any], measure: str) -> None:
    """Single games plus their rolling average, one pair of lines per period."""
    encoding, rows = specification["encoding"], specification["data"]["values"]
    if "lineKey" in specification["usermeta"]:
        return
    average = next((row["kind"] for row in rows if row.get("kind") != "Game"), "")
    for row in rows:
        if row.get("kind") == "Game":
            row["kind"] = "Single game"
        row["game_day"] = _day(row.get("game_date"))
    for channel in ("strokeDash", "strokeWidth"):
        encoding[channel] = _rename(encoding[channel], {"Game": "Single game"})
    encoding["x"]["title"] = "Game number within each period"
    # College opponents are stored as numeric source ids, which tell a reader nothing.
    named = any(row.get("opponent") and not str(row["opponent"]).isdigit() for row in rows)
    encoding["tooltip"] = [
        {"field": "window", "type": "nominal", "title": "Period"},
        {"field": "kind", "type": "nominal", "title": "Line"},
        {"field": "game", "type": "quantitative", "title": "Game number"},
        *([{"field": "game_day", "type": "nominal", "title": "Date"}] if any(row["game_day"] for row in rows) else []),
        *([{"field": "opponent", "type": "nominal", "title": "Opponent"}] if named else []),
        {"field": "value", "type": "quantitative", "title": measure, "format": ".3~f"},
    ]
    specification["usermeta"]["lineKey"] = [{"label": "Single game", "dashed": True}, *([{"label": average, "dashed": False}] if average else [])]
    specification["usermeta"]["description"] = (
        "Dotted lines are single games. "
        + (f"Solid lines are the {average}, which smooths out one-off results." if average else ""))


def _lineup_chart(specification: dict[str, Any], periods: tuple[str, str]) -> None:
    for row in specification["data"]["values"]:
        row["status"] = str(row.get("status", "")).capitalize()
    specification["encoding"]["color"]["legend"] = {"title": "Lineup status"}
    for item in specification["encoding"].get("tooltip", []):
        if item.get("title") == "Window status":
            item["title"] = "Lineup status"
    specification["usermeta"]["description"] = (
        "Net rating is points scored minus points allowed per 100 possessions with these five on the floor. "
        f"Returning lineups played in both periods, new ones only in {periods[1]}, and departed ones only in {periods[0]}.")


def clarify_charts(bundle: Any) -> Any:
    """Name the compared periods and the measured metric on every chart of a report."""
    run = getattr(bundle, "run", None)
    if run is None or not bundle.charts:
        return bundle
    periods = period_names(run)
    charts = []
    for chart in bundle.charts:
        names: dict[str, str] = {}
        if periods:
            scope = run.scope
            names = {"Baseline": periods[0], "Reference": periods[0], "Comparison": periods[1],
                     f"Baseline {scope.baseline.season}": periods[0], f"Comparison {scope.comparison.season}": periods[1]}
        specification = _rename(chart.specification, names)
        meta = specification["usermeta"] = {**(specification.get("usermeta") or {})}
        encoding = specification.get("encoding")
        rows = (specification.get("data") or {}).get("values") or []
        if periods and {str(row.get("window")) for row in rows} == set(periods):
            meta["periodRoles"] = {periods[0]: "baseline", periods[1]: "comparison"}
        if isinstance(encoding, dict) and meta.get("chartKind") != "metric-rows":
            measure = _axis_title(encoding.get("y"))
            color = encoding.get("color") if isinstance(encoding.get("color"), dict) else {}
            if (encoding.get("x") or {}).get("field") == "season" and rows and all(row.get("season_label") for row in rows):
                for item in encoding.get("tooltip") or []:
                    if item.get("field") == "season":
                        item["field"] = "season_label"
            if (encoding.get("strokeDash") or {}).get("field") == "kind":
                _game_chart(specification, measure)
            elif color.get("field") == "status" and periods:
                _lineup_chart(specification, periods)
            elif color.get("field") == "window" and (encoding.get("xOffset") or {}).get("field") == "window":
                meta["description"] = "Each pair of bars shows how often shots came from that zone in each period, not how often they went in."
            if color.get("field") == "window" and measure:
                meta["measureLabel"] = measure
                if periods and "periodRoles" in meta:
                    color["scale"] = {**(color.get("scale") or {}), "domain": list(periods)}
                    color["legend"] = {"title": measure, "labelLimit": 320, "labelExpr":
                                       f"datum.label + (datum.value === {json.dumps(periods[0])} ? ' (baseline)' : ' (comparison)')"}
            _fill_titles(encoding, measure)
        if ("periodRoles" in meta and "rangeNote" not in meta and run.scope.comparison_design == "full_seasons"
                and run.scope.comparison.season - run.scope.baseline.season > 1):
            meta["rangeNote"] = "Only the first and last seasons of the range are shown here."
            meta["description"] = " ".join(filter(None, [meta.get("description"), meta["rangeNote"]]))
        charts.append(chart.model_copy(update={"title": _title(chart.title, periods), "specification": specification}))
    return bundle.model_copy(update={"charts": charts})
