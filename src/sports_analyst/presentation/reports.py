from __future__ import annotations

import html
import json
import re
from copy import deepcopy

from sports_analyst.models import InvestigationBundle
from sports_analyst.presentation.teams import rgb_csv, team_report_palette


def _model_html(text: str) -> str:
    """Escape model text, then show its Markdown emphasis instead of its punctuation."""
    escaped = html.escape(re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE))
    escaped = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<strong>\1</strong>", escaped)
    return re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"<em>\1</em>", escaped)


def _window_label(window) -> str:
    if window.segment:
        return f"{window.season} {window.segment.replace('_', ' ').title()}"
    return f"{window.season} W{window.weeks[0]}–{window.weeks[1]}"


def _subject_label(run) -> str:
    def name(subject):
        return subject.display_name or subject.id

    if run.subject is None:
        return run.scope.team
    # Runs held by an older worker may predate the optional head-to-head field.
    comparison_subject = getattr(run, "comparison_subject", None)
    return f"{name(run.subject)} vs {name(comparison_subject)}" if comparison_subject else run.subject.id


def _scope_label(scope) -> str:
    if scope.comparison_design == "head_to_head":
        seasons = scope.baseline.season if scope.baseline.season == scope.comparison.season else (
            f"{scope.baseline.season}–{scope.comparison.season}, each season compared separately")
        return f"Head-to-head · {seasons}"
    if scope.comparison_design == "full_seasons":
        return f"Season range {scope.baseline.season}–{scope.comparison.season} (available games)"
    baseline = _window_label(scope.baseline)
    comparison = _window_label(scope.comparison)
    return f"{baseline} → {comparison}"


def _domain_label(domain: str) -> str:
    return {"passing": "passing", "rushing": "rushing", "offense": "overall offensive", "defense": "defensive"}.get(domain, domain)


def _play_context(play) -> str:
    parts = [value for value in (play.window, play.evidence_role, play.selection_metric, play.selection_reason) if value]
    context = play.visualization.cfb_statistics if play.visualization and play.sport == "cfb" else {}
    selected = context.get("selected_play") or {}
    for key, label in (("air_yards", "Air yards"), ("yards_after_catch", "YAC"),
                       ("pass_direction", "Pass direction"), ("rush_direction", "Rush direction"), ("pass_depth", "Pass depth")):
        if selected.get(key) is not None:
            parts.append(f"{label}: {selected[key]} ({selected.get(key + '_source', 'provider-derived context')})")
    if selected.get("formation"):
        parts.append(f"Formation: {selected['formation']} ({selected.get('formation_source', 'source recorded')}); not exact alignment")
    personnel = selected.get("personnel_context") or {}
    if personnel:
        parts.append(f"Personnel: {personnel.get('status', 'unknown')}. {personnel.get('scope', '')}")
    provenance = (context.get("source_provenance") or {}).get("provenance") or {}
    if provenance:
        sources = sorted({item["provider_id"] for item in provenance.values()})
        parts.append("Sources: " + ", ".join(sources))
        for method in ("text_parsed", "model_derived"):
            fields = sorted(key for key, item in provenance.items() if item.get("method") == method)
            if fields:
                parts.append(method.replace("_", " ").capitalize() + ": " + ", ".join(fields))
    source_detail = context.get("source_provenance") or {}
    conflicts = source_detail.get("conflicts") or {}
    if conflicts:
        parts.append("Source disagreements (field-policy resolution): " + ", ".join(sorted(conflicts)))
    for provider, status in (source_detail.get("secondary_status") or {}).items():
        if status != "acquired":
            parts.append(f"{provider}: {status}")
    if selected.get("model_identity"):
        parts.append("Model bundle: " + selected["model_identity"])
    return " · ".join(parts)


def render_markdown(bundle: InvestigationBundle) -> str:
    scope = bundle.run.scope
    domain = _domain_label(bundle.run.analysis_domain)
    subject = _subject_label(bundle.run)
    lines = [
        f"# {subject} {domain} report",
        "",
        bundle.summary,
        "",
        f"**Question:** {bundle.run.question}  ",
        f"**Scope:** {_scope_label(scope)} ({scope.season_type})  ",
        f"**Report ID:** `{bundle.run.investigation_id}`",
        "",
        "## Findings",
        "",
    ]
    for claim in bundle.claims:
        citations = ", ".join(f"`{identifier}`" for identifier in claim.evidence_ids)
        lines.append(f"- **{claim.claim_type.value.title()} · {claim.confidence}:** {claim.statement} [{citations}]")
    head_to_head = getattr(bundle.run, "comparison_subject", None) is not None
    columns = (f"{_subject_label(bundle.run).replace(' vs ', ' | ')} | Difference" if head_to_head else "Baseline | Comparison | Change")
    lines.extend(["", "## Metrics", "", f"| Metric | {columns} | N |", "|---|---:|---:|---:|---:|"])
    for item in bundle.aggregate_evidence:
        if item.baseline_value is not None and item.comparison_value is not None:
            lines.append(f"| {item.label} | {item.baseline_value:.4f} | {item.comparison_value:.4f} | {item.value} | {item.sample_size} |")
    seasonal = [item for item in bundle.aggregate_evidence if item.metric.startswith("seasonal_")]
    if seasonal:
        lines.extend(["", "## Season-by-season measurements", "", "| Season / metric | Value | N |", "|---|---:|---:|"])
        lines.extend(f"| {item.label} | {item.value} | {item.sample_size} |" for item in seasonal)
    lines.extend(["", "## Representative evidence", ""])
    for play in bundle.play_evidence:
        value = f"EPA {play.epa}" if play.epa is not None else f"Value {play.metric_value}" if play.metric_value is not None else "Play"
        lines.append(f"- `{play.game_id}/{play.play_id}` — {value}: {play.description} (`{play.evidence_id}`)")
        if _play_context(play):
            lines.append(f"  {_play_context(play)}")
    lines.extend(["", "## Methodological caveats", ""])
    lines.extend(f"- {caveat}" for caveat in bundle.methodological_caveats)
    lines.extend(["", "## Data provenance", ""])
    for manifest in bundle.dataset_manifests:
        lines.append(
            f"- {manifest.season} {manifest.dataset}: `{manifest.sha256}` — {manifest.attribution} [{manifest.license}]({manifest.source_url})"
        )
    return "\n".join(lines) + "\n"


def _themed_chart_specification(specification: dict, team: str, sport: str = "nfl") -> dict:
    themed = deepcopy(specification)
    palette = team_report_palette(team, sport)
    encoding = themed.get("encoding")
    if isinstance(encoding, dict) and isinstance(encoding.get("color"), dict):
        color = encoding["color"]
        scale = color.get("scale") if isinstance(color.get("scale"), dict) else {}
        color["scale"] = {**scale, "range": [palette.display_primary, palette.display_secondary]}

    meta = themed.get("usermeta", {})
    if meta.get("chartKind") == "metric-rows":
        domain = meta.get("colorLabels", meta.get("seriesLabels", []))
        colors = [palette.display_primary, palette.display_secondary, "#A9C9F4", "#DBB3E7", "#B4D8B5", "#E8C69F"]
        grouped = meta.get("comparisonKind") == "grouped-observations" and not meta.get("colorField")
        color_range = [colors[0 if grouped else i % len(colors)] for i in range(len(domain))]
        shapes = ["circle", "square", "diamond", "triangle-up", "cross", "triangle-down"]
        legend = None if grouped else {"title": meta.get("colorTitle") or (
            "Seasons" if meta.get("comparisonKind") == "season-trend" else "Periods"), "orient": "top"}
        for plot in themed.get("vconcat", []):
            plot["width"] = 640
            if meta.get("categoryLayout") != "rows":
                plot["height"] = 130
            plot.get("title", {}).update(color="#EDF5FA")
            for layer in plot.get("layer", []):
                mark = layer.get("mark", {})
                encoding = layer.get("encoding", {})
                color = encoding.get("color", {})
                if color.get("field"):
                    color["scale"] = {"domain": domain, "range": color_range}
                    # Every plot shares one color scale, so Vega-Lite merges their legends into one. Give every
                    # layer the same legend setting; mixing a legend with `None` logs "Conflicting legend property".
                    color["legend"] = legend
                if mark.get("type") == "point" and mark.get("opacity") != .001:
                    mark["opacity"] = 1
                    encoding["shape"] = {"field": meta.get("colorField", meta["seriesField"]), "type": "nominal", "legend": legend,
                        "scale": {"domain": domain, "range": [shapes[0 if grouped else i % len(shapes)] for i in range(len(domain))]}}
                if mark.get("type") == "text":
                    encoding["color"] = {"value": "#EDF5FA"}
                    if meta.get("categoryLayout") != "rows" and len(plot.get("data", {}).get("values", [])) > 8:
                        mark["opacity"] = 0
        themed["spacing"] = 32

    config = themed.get("config") if isinstance(themed.get("config"), dict) else {}
    themed["background"] = "transparent"
    themed["config"] = {
        **config,
        "view": {"stroke": None},
        "axis": {
            "labelColor": "#AFC0D3",
            "titleColor": "#E7EDF6",
            "domainColor": "#3B5068",
            "gridColor": "#2C4057",
            "gridOpacity": 0.55,
            "tickColor": "#3B5068",
        },
        "legend": {"labelColor": "#C7D3E0", "titleColor": "#E7EDF6"},
        "title": {"color": "#EDF5FA"},
    }
    return themed


def _chart_svg(specification: dict, team: str, sport: str = "nfl") -> str:
    meta = specification.get("usermeta", {})
    if meta.get("displayMode") == "matrix":
        headers = "".join(f"<th>{html.escape(period)}</th>" for period in meta["expectedPeriods"])
        body = []
        for row in meta["comparisonSummary"]:
            cells = []
            for cell in row["cells"]:
                content = "<br>".join(html.escape(entry["value"]) + (
                    f" <small>(sample {entry['sample']:,})</small>" if entry.get("sample") is not None else "")
                    for entry in cell["entries"]) or "— <small>No measurement</small>"
                cells.append(f"<td>{content}</td>")
            name = " · ".join(filter(None, [row["category"], row["metric"]]))
            body.append(f"<tr><th>{html.escape(name)}</th>{''.join(cells)}</tr>")
        return (f"<div style='overflow-x:auto'><table><thead><tr><th>Metric / category</th>{headers}</tr></thead>"
                f"<tbody>{''.join(body)}</tbody></table></div>")
    themed = _themed_chart_specification(specification, team, sport)
    # Vega-Lite specs must be JSON data. Polars can surface Python date/datetime
    # values in chart rows, so normalize the complete spec before conversion and
    # before the diagnostic fallback below.
    json_safe = json.loads(json.dumps(themed, default=str))
    try:
        import vl_convert as vlc

        return vlc.vegalite_to_svg(json_safe)
    except Exception:
        return f"<pre>{html.escape(json.dumps(json_safe, indent=2))}</pre>"


def _chart_note(specification: dict) -> str:
    note = specification.get("usermeta", {}).get("description")
    return f"<p>{html.escape(note)}</p>" if note else ""


def render_html(bundle: InvestigationBundle) -> str:
    from sports_analyst.analysis.research.presentation import refresh_chart_presentation

    bundle = refresh_chart_presentation(bundle)
    scope = bundle.run.scope
    domain = _domain_label(bundle.run.analysis_domain)
    subject = _subject_label(bundle.run)
    palette_team = bundle.run.subject.team_id if bundle.run.subject and bundle.run.subject.team_id else scope.team
    palette = team_report_palette(palette_team, bundle.run.sport)
    comparison_label = _scope_label(scope)
    claims = "".join(
        f'<article class="claim"><span>{html.escape(claim.claim_type.value)} · {claim.confidence}</span>'
        f"<p>{_model_html(claim.statement)}</p><code>{html.escape(', '.join(claim.evidence_ids))}</code></article>"
        for claim in bundle.claims
    )
    charts = "".join(
        f'<section class="chart"><h2>{html.escape(chart.title)}</h2>{_chart_note(chart.specification)}'
        f"{_chart_svg(chart.specification, palette_team, bundle.run.sport)}</section>"
        for chart in bundle.charts
    )
    plays = "".join(
        "<tr>"
        f"<td>{html.escape(play.game_id)}</td>"
        f"<td>{play.play_id}</td>"
        f"<td>{play.epa if play.epa is not None else play.metric_value}</td>"
        f"<td>{html.escape(play.description)}<br><small>{html.escape(_play_context(play))}</small></td>"
        "</tr>"
        for play in bundle.play_evidence
    )
    caveats = "".join(f"<li>{html.escape(item)}</li>" for item in bundle.methodological_caveats)
    attribution = " ".join(html.escape(item.attribution) for item in bundle.dataset_manifests)
    styles = f"""
:root{{--team-primary:{palette.primary};--team-secondary:{palette.secondary};--team-accent:{palette.display_primary};
--team-accent-alt:{palette.display_secondary};--team-primary-rgb:{rgb_csv(palette.primary)};--team-secondary-rgb:{rgb_csv(palette.secondary)};
color-scheme:dark}}
*{{box-sizing:border-box}}
body{{font:16px/1.6 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif;max-width:1120px;margin:auto;padding:40px;
background:radial-gradient(circle at 100% 0,rgba(var(--team-primary-rgb),.18),transparent 34rem),#09111d;color:#e7edf6}}
header{{position:relative;border:1px solid #2b3d52;border-top:6px solid var(--team-accent);border-radius:16px;padding:30px;
background:linear-gradient(135deg,rgba(var(--team-primary-rgb),.14),rgba(var(--team-secondary-rgb),.05) 58%,#101d2c)}}
header:after{{content:"";position:absolute;right:28px;top:28px;width:72px;height:8px;border-radius:999px;
background:linear-gradient(90deg,var(--team-primary) 0 50%,var(--team-secondary) 50%)}}
h1{{max-width:850px;font-size:42px;line-height:1.12;margin:.25em 0 .35em}} h2{{margin:34px 0 12px;color:#f4f7fb}}
.eyebrow,.claim>span{{color:var(--team-accent-alt);text-transform:uppercase;letter-spacing:.12em;font-size:12px;font-weight:700}}
.claim,section{{background:#111e2d;border:1px solid #2b3d52;border-radius:14px;padding:20px;margin:14px 0}}
.claim{{border-left:4px solid var(--team-accent)}} .claim p{{font-size:17px;margin:.55rem 0}}
.chart{{overflow:hidden;border-top:3px solid var(--team-accent)}}
code{{color:var(--team-accent-alt);font-size:11px}}
table{{width:100%;border:1px solid #2b3d52;border-collapse:separate;border-spacing:0;border-radius:12px;overflow:hidden}}
thead{{background:rgba(var(--team-primary-rgb),.22)}} td,th{{padding:12px;border-bottom:1px solid #2b3d52;text-align:left}}
th{{color:var(--team-accent-alt)}} tbody tr:last-child td{{border-bottom:0}}
svg{{display:block;max-width:100%;height:auto;margin-inline:auto}}
footer{{margin-top:36px;padding-top:18px;border-top:2px solid var(--team-accent);color:#9aabba;font-size:13px}}
@media(max-width:700px){{body{{padding:18px}}header{{padding:22px}}header:after{{display:none}}h1{{font-size:32px}}}}
@media print{{*{{print-color-adjust:exact;-webkit-print-color-adjust:exact}}body{{max-width:none;padding:0}}}}
"""
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{html.escape(subject)} {html.escape(domain)} report</title><style>{styles}</style></head><body>
<header><div class="eyebrow">Open Sports Analyst · Evidence-bound report</div>
<h1>{html.escape(subject)} {html.escape(domain)} report</h1><p>{_model_html(bundle.summary)}</p>
<small>{comparison_label} · {html.escape(bundle.run.investigation_id)}</small></header>
<main><h2>Findings</h2>{claims}{charts}<h2>Representative evidence</h2><table><thead>
<tr><th>Game</th><th>Play</th><th>Value</th><th>Description</th></tr></thead><tbody>{plays}</tbody></table>
<h2>Methodological caveats</h2><ul>{caveats}</ul></main>
<footer><p>{attribution}</p></footer></body></html>"""
