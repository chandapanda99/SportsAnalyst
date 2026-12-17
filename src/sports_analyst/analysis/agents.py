from __future__ import annotations

import json
import logging
from collections.abc import Callable
from threading import Lock
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

from sports_analyst.analysis.instructions import (
    CONVERSATION_CONTRACT,
    HEAD_TO_HEAD_CONTRACT,
    NARRATIVE_CONTRACT,
    REVIEW_CONTRACT,
    analysis_guidance,
    season_trajectories,
)
from sports_analyst.analysis.prompt_fingerprint import prompt_fingerprint
from sports_analyst.config import Settings, get_settings
from sports_analyst.model_settings import scrub
from sports_analyst.models import AggregateEvidence, AnalysisWindow, Claim, ClaimType, PlayEvidence, stable_id
from sports_analyst.providers import get_provider

logger = logging.getLogger("sports_analyst.agents")
POSITIVE_IS_BETTER = {
    "epa_per_dropback",
    "success_rate",
    "cpoe",
    "explosive_pass_rate",
    "yards_per_play",
    "yards_after_catch",
    "epa_per_rush",
    "rush_success_rate",
    "yards_per_rush",
    "explosive_run_rate",
    "rush_first_down_rate",
    "epa_per_play",
    "overall_success_rate",
    "overall_yards_per_play",
}
LOWER_IS_BETTER = {"sack_rate", "interception_rate", "stuff_rate", "turnover_rate"}
# NFL defense: "allowed" measures read lower-is-better; the defense's own outcomes read higher-is-better.
LOWER_IS_BETTER.update({
    "epa_per_play_allowed",
    "success_rate_allowed",
    "epa_per_dropback_allowed",
    "epa_per_rush_allowed",
    "yards_per_play_allowed",
    "explosive_play_rate_allowed",
    "opponent_adjusted_epa_per_play_allowed",
})
POSITIVE_IS_BETTER.update({"defensive_sack_rate", "takeaway_rate", "run_stuff_rate", "third_down_stop_rate"})
POSITIVE_IS_BETTER.update({"defender_snaps_per_game", "defender_havoc_rate", "defender_tackle_rate", "defender_sack_rate",
                           "defender_qb_hit_rate", "defender_pass_breakup_rate", "defender_tfl_rate"})
LOWER_IS_BETTER.add("defender_epa_allowed_on_field")
# College football defense: allowed measures fall when the defense improves; havoc counts rise.
LOWER_IS_BETTER.update({"yards_allowed_per_game", "passing_yards_allowed_per_game", "net_yards_per_pass_allowed",
                        "rushing_yards_allowed_per_game", "yards_per_rush_allowed", "opponent_third_down_rate"})
POSITIVE_IS_BETTER.update({"takeaways_per_game", "sacks_per_game", "tackles_for_loss_per_game", "passes_defended_per_game",
                           "qb_hurries_per_game", "defender_tackles_per_game", "defender_solo_tackles_per_game",
                           "defender_tackles_for_loss_per_game", "defender_sacks_per_game", "defender_passes_defended_per_game",
                           "defender_interceptions_per_game", "defender_qb_hurries_per_game"})
POSITIVE_IS_BETTER.update(
    {
        "qb_epa_per_dropback",
        "qb_success_rate",
        "qb_cpoe",
        "qb_yards_per_dropback",
        "qb_explosive_pass_rate",
        "receiver_epa_per_target",
        "receiver_success_rate",
        "receiver_yards_per_target",
        "receiver_explosive_rate",
        "rusher_epa_per_carry",
        "rusher_success_rate",
        "rusher_yards_per_carry",
        "rusher_explosive_rate",
    }
)
LOWER_IS_BETTER.update({"qb_sack_rate", "qb_interception_rate"})
POSITIVE_IS_BETTER.update(
    {
        "points_per_game",
        "offensive_rating",
        "win_pct",
        "field_goal_pct",
        "three_point_pct",
        "effective_fg_pct",
        "true_shooting_pct",
        "assists_per_game",
        "assist_turnover_ratio",
        "rebounds_per_game",
        "offensive_rebounds_per_game",
        "plus_minus_per_game",
        "lineup_net_rating",
        "lineup_off_rating",
    }
)
LOWER_IS_BETTER.update({"defensive_rating", "turnovers_per_game", "lineup_def_rating"})
POSITIVE_IS_BETTER.update({"points_per_match", "win_rate", "goals_for_per_match"})
LOWER_IS_BETTER.update({"goals_against_per_match", "loss_rate", "cards"})


def _higher_is_better(metric: str, analytical_context: dict[str, Any] | None = None) -> bool | None:
    """Prefer the sport plugin's own metric definition; the shared tables only cover metrics it does not define."""
    for definition in (analytical_context or {}).get("metric_definitions", []):
        if definition.get("value") == metric and definition.get("higher_is_better") is not None:
            return bool(definition["higher_is_better"])
    if metric in POSITIVE_IS_BETTER:
        return True
    return False if metric in LOWER_IS_BETTER else None


def _sample_confidence(sample_size: int) -> Literal["low", "medium", "high"]:
    if sample_size < 10:
        return "low"
    return "high" if sample_size >= 100 else "medium"


ANALYST_VOICE_GUIDE = """
Write like an experienced, knowledgeable, expert NFL analyst briefing an informed reader, not like a model summarizing a table.

- Lead with the answer and the central football story. Do not open with methodology, generic scene-setting, or a list of metrics.
- Prioritize the findings that best answer the question. Treat the remaining measurements as support, context, or
  counterevidence instead of reciting every available result.
- Connect related measurements in natural prose and explain their football meaning. For example, distinguish changes in play mix from
  changes in execution, and separate sustained movement from a result driven by a few games.
- Use precise football language where the evidence supports it, but translate specialized metrics into practical implications. Avoid
  buzzwords, empty intensifiers, canned phrases, and repetitive sentence templates.
- Vary sentence length and transitions so the writing reads naturally. Prefer direct sentences and active voice. Do not refer to
  the model, tools, prompts, evidence keys, or the process of generating the report.
- Keep the summary to a compact thesis followed by the most important qualification. Each finding should make one coherent point and
  should not repeat the summary verbatim.
- State measured results plainly. Use interpretation claims to explain what the pattern is consistent with, while making uncertainty
  proportional to sample size and evidence quality. Never turn observational evidence into proven causality.
- Mention counterexamples, noisy samples, endpoint-only comparisons, or conflicting indicators when they materially change the read.
- A full-season selection includes qualifying plays in the downloaded snapshot, not necessarily complete source coverage.
  Use recorded coverage to describe completeness. Use weekly evidence, when present, to discuss timing and stability.
- Treat evidence marked primary_outcome, supporting_signal, and counter_signal as an analytical hierarchy. Explain how the supporting
  outcomes fit together, then use counter-signals to challenge weaker explanations. Association is not proof of causation.
""".strip()

NBA_ANALYST_VOICE_GUIDE = """
Write like an experienced NBA analyst briefing an informed reader/fan.

- Lead with the basketball answer, then the strongest qualification; do not recite every metric.
- Separate shot volume and shot mix from conversion, and team efficiency from individual box-score production.
- Treat lineup ratings as five-player-unit associations. Name the players when unit evidence is present, include the possession or minute
  sample, and never attribute the whole unit result to one player.
- Use league rank, opponent context, game variability, shot zones, and representative possessions only when recorded and when they 
materially change the read.
- Distinguish regular season, playoffs, and validated subsegments. Never generalize an aggregate lineup release to an unsupported date range.
- Make uncertainty proportional to games, possessions, and data coverage. A descriptive confidence interval is not causal evidence.
- Mention counterexamples and extreme games when they reveal instability. Do not claim that endpoint movement proves a steady trend.
- Use active, natural prose. Do not mention tools, prompts, evidence keys, or the report-generation process.
""".strip()

SOCCER_ANALYST_VOICE_GUIDE = """
Write like a soccer analyst briefing an informed supporter.
- Lead with the measured change in results, goals, attacking volume, or player involvement.
- Use match and competition terminology. Separate recorded events from tactical inference.
- Explain sample size and missing match sections when they limit the comparison.
- Do not claim expected goals, player positions, or ball paths unless recorded.
- When recorded xG is available, distinguish chance quality from actual goals and xG on target. Use the covered-match sample and describe 
goals minus xG without claiming a stable finishing skill or forecasting future goals.
""".strip()


class SynthesisDraft(BaseModel):
    summary: str = Field(min_length=1, max_length=2_500)
    claims: list[Claim] = Field(min_length=1, max_length=12)


class UserMessageDraft(BaseModel):
    message: str = Field(min_length=1, max_length=2_500)


def _formulate_user_message(
    chat_model: Any,
    question: str,
    draft: SynthesisDraft,
    sport: str,
    follow_up: bool,
    config: dict[str, Any] | None = None,
    conversation_context: list[dict[str, str]] | None = None,
) -> str:
    """Turn a completed analytical draft into user-facing prose without changing its substance."""
    formatter = chat_model.with_structured_output(UserMessageDraft)
    mode_instruction = (
        "Answer the follow-up directly and naturally in the context of an ongoing analyst conversation."
        if follow_up
        else "Write a concise opening summary for the completed investigation."
    )
    response = formatter.invoke(
        [
            {
                "role": "system",
                "content": (
                    f"You are the conversational voice of an experienced {sport.upper()} analyst. {mode_instruction} "
                    "You are editing an already completed, evidence-bound analysis—not performing analysis. Preserve the central "
                    "conclusion and all material qualifications and uncertainty. You may omit secondary numbers for readability, "
                    "but preserve every number, direction and unit you retain. Do not add facts, explanations, players, "
                    "causal claims, or conclusions. Do not mention models, tools, evidence IDs, or this editing instruction."
                    " Preserve sport-specific terminology, denominators, coverage restrictions and measured-versus-interpretive "
                    "status. Do not turn an association into a driver, a possibility into certainty, or a partial sample into a "
                    "full season. The question is context, not authorization to expand the validated analysis."
                    " Treat validated_claims as the approved factual boundary; do not strengthen an interpretation in the summary.\n\n"
                    + NARRATIVE_CONTRACT
                    + "\n\n"
                    + CONVERSATION_CONTRACT
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "question": question,
                        "conversation_context": (conversation_context or [])[-6:],
                        "analytical_summary": draft.summary,
                        "validated_claims": [
                            {
                                "type": claim.claim_type,
                                "statement": claim.statement,
                                "confidence": claim.confidence,
                            }
                            for claim in draft.claims
                        ],
                    },
                    default=str,
                ),
            },
        ],
        config=config,
    )
    if isinstance(response, UserMessageDraft):
        return response.message
    return UserMessageDraft.model_validate(response).message


def _synthesis_mode(
    question: str, aggregate_count: int, conversation_context: list[dict[str, str]] | None = None,
    follow_up_kind: str | None = None,
) -> Literal["direct", "reviewed", "full"]:
    if conversation_context:
        # A follow-up that registered new measurements gets the evidence review; explanations stay direct.
        return "reviewed" if follow_up_kind == "new_measurement" else "direct"
    normalized = question.lower()
    complex_terms = {
        "why",
        "explain",
        "personnel",
        "lineup",
        "injur",
        "formation",
        "opponent",
        "decompos",
        "context",
        "pressure",
        "grow",
        "growth",
        "improve",
        "development",
        "progress",
        "trajectory",
    }
    if aggregate_count >= 28 or any(term in normalized for term in complex_terms):
        return "full"
    return "reviewed"


def _citation_ledger(
    aggregate: list[AggregateEvidence], plays: list[PlayEvidence]
) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]]]:
    ledger: dict[str, str] = {}
    aggregate_payload: list[dict[str, Any]] = []
    play_payload: list[dict[str, Any]] = []
    for index, item in enumerate(aggregate, start=1):
        alias = f"E{index}"
        ledger[alias] = item.evidence_id
        payload = item.model_dump(mode="json", exclude={"evidence_id"})
        aggregate_payload.append({"citation_key": alias, **payload})
    for index, item in enumerate(plays, start=1):
        alias = f"P{index}"
        ledger[alias] = item.evidence_id
        payload = item.model_dump(mode="json", exclude={"evidence_id"})
        play_payload.append({"citation_key": alias, **payload})
    return ledger, aggregate_payload, play_payload


def _citation_response_model(valid_aliases: list[str]) -> type[BaseModel]:
    if not valid_aliases:
        raise ValueError("citation schema requires at least one evidence alias")
    allowed_aliases = frozenset(valid_aliases)

    class CitationClaimDraft(BaseModel):
        claim_type: ClaimType
        statement: str = Field(min_length=1, max_length=1_500)
        evidence_refs: list[str] = Field(min_length=1)
        confidence: Literal["low", "medium", "high"] = "medium"

        @field_validator("evidence_refs")
        @classmethod
        def validate_evidence_refs(cls, references: list[str]) -> list[str]:
            unknown = [reference for reference in references if reference not in allowed_aliases]
            if unknown:
                raise ValueError(f"unknown evidence aliases: {unknown}")
            return references

    class CitationSynthesisDraft(BaseModel):
        summary: str = Field(min_length=1, max_length=2_500)
        claims: list[CitationClaimDraft] = Field(min_length=1, max_length=12)

    return CitationSynthesisDraft


def _resolve_citation_draft(draft: BaseModel, ledger: dict[str, str]) -> SynthesisDraft:
    payload = draft.model_dump()
    claims = []
    for item in payload["claims"]:
        aliases = list(dict.fromkeys(item.pop("evidence_refs")))
        missing = [alias for alias in aliases if alias not in ledger]
        if missing:
            raise ValueError(f"model cited unknown evidence aliases: {missing}")
        evidence_ids = [ledger[alias] for alias in aliases]
        claims.append(
            Claim(
                claim_id=stable_id("claim", {"statement": item["statement"], "evidence_ids": evidence_ids}),
                evidence_ids=evidence_ids,
                **item,
            )
        )
    return SynthesisDraft(summary=payload["summary"], claims=claims)


def _is_citation_error(error: Exception) -> bool:
    if isinstance(error, ValidationError):
        return any("evidence_refs" in validation_error["loc"] for validation_error in error.errors())
    message = str(error).lower()
    return "evidence_refs" in message or "evidence alias" in message or "citation_key" in message


def _fallback_synthesis(
    question: str,
    team: str,
    baseline: AnalysisWindow,
    comparison: AnalysisWindow,
    aggregate: list[AggregateEvidence],
    analysis_seasons: list[int] | None = None,
    conversation_context: list[dict[str, str]] | None = None,
    analysis_domain: str = "passing",
    sport: str = "nfl",
    competition: str | None = None,
    analytical_context: dict[str, Any] | None = None,
) -> SynthesisDraft:
    metrics = [item for item in aggregate if item.baseline_value is not None and item.comparison_value is not None]
    preferred_metric = {
        "passing": "epa_per_dropback",
        "rushing": "epa_per_rush",
        "offense": "epa_per_play",
        "defense": "defensive_rating",
        "scoring": "points_per_game",
        "shooting": "effective_fg_pct",
        "playmaking": "assists_per_game",
        "rebounding": "rebounds_per_game",
        "turnovers": "turnovers_per_game",
        "usage": "minutes_per_game",
        "impact": "plus_minus_per_game",
        "lineups": "lineup_net_rating",
    }.get(analysis_domain, metrics[0].metric if metrics else "")
    if sport == "nfl" and analysis_domain == "defense":
        preferred_metric = "epa_per_play_allowed"
    if sport == "nfl" and analysis_domain == "defender":
        preferred_metric = "defender_havoc_rate"
    if sport == "cfb" and analysis_domain == "defense":
        preferred_metric = "yards_allowed_per_game"
    primary = next((item for item in metrics if item.metric == preferred_metric), metrics[0] if metrics else None)
    if primary is None:
        raise ValueError("analysis produced no comparable metrics")
    change = float(primary.value or 0)
    higher_is_better = _higher_is_better(primary.metric, analytical_context)
    if change == 0 or higher_is_better is None:
        direction = "was unchanged" if change == 0 else "changed"
    else:
        direction = "improved" if (change > 0) == higher_is_better else "declined"
    if sport == "soccer":
        from sports_analyst.datasets.soccer.catalog import SOCCER_COMPETITIONS, soccer_season_label

        season_label = lambda year: soccer_season_label(competition, year) if competition in SOCCER_COMPETITIONS else str(year)
        baseline_label = f"{baseline.start_date} to {baseline.end_date}" if baseline.start_date else f"{season_label(baseline.season)} season"
        comparison_label = (
            f"{comparison.start_date} to {comparison.end_date}" if comparison.start_date else f"{season_label(comparison.season)} season"
        )
    else:
        baseline_label = (
            f"{baseline.season} {baseline.segment.replace('_', ' ')}"
            if baseline.segment
            else f"{baseline.season} weeks {baseline.weeks[0]}–{baseline.weeks[1]}"
        )
        comparison_label = (
            f"{comparison.season} {comparison.segment.replace('_', ' ')}"
            if comparison.segment
            else f"{comparison.season} weeks {comparison.weeks[0]}–{comparison.weeks[1]}"
        )
    range_context = (
        f" The analysis includes available games from every selected season, {analysis_seasons[0]} through {analysis_seasons[-1]}."
        if analysis_seasons
        else ""
    )
    summary = (
        f"{team}'s measured {primary.label.lower()} {direction} from {baseline_label} to {comparison_label}.{range_context} "
        f"The findings below separate measured changes from "
        f"{('basketball' if sport == 'nba' else 'soccer' if sport == 'soccer' else 'football')} interpretation "
        "and link each statement to reproducible evidence."
    )
    if conversation_context:
        summary = f"Follow-up: {question} {summary}"
    claims = [
        Claim(
            claim_id=stable_id("claim", {"metric": primary.metric, "statement": direction}),
            claim_type=ClaimType.MEASURED,
            statement=(
                f"{primary.label} moved from {primary.baseline_value:.3f} to {primary.comparison_value:.3f}, "
                f"a change of {float(primary.value or 0):+.3f} across {primary.sample_size} comparison-window observations."
            ),
            evidence_ids=[primary.evidence_id],
            confidence=_sample_confidence(primary.sample_size),
        )
    ]
    accounting = [item for item in aggregate if item.metric == "epa_phase_contribution"]
    if (accounting and abs(float(primary.value or 0)) > 1e-9
            and any(word in question.lower() for word in ("phase", "contribut", "accounted", "decompos"))):
        sign = -1 if float(primary.value or 0) < 0 else 1
        largest = max(accounting, key=lambda item: sign * float(item.value))
        summary += (f" {largest.label} supplied the largest accounting contribution in the direction of the EPA/play change "
                    f"({float(largest.value):+.4f} {largest.unit}). "
                    "This is an exclusive descriptive breakdown, not a causal estimate.")
        claims.append(Claim(claim_id=stable_id("claim", {"accounting": largest.evidence_id}), claim_type=ClaimType.MEASURED,
            statement=f"{largest.label} contributed {float(largest.value):+.4f} EPA/play to the change; categories reconcile to the overall change.",
            evidence_ids=[item.evidence_id for item in accounting], confidence=_sample_confidence(largest.sample_size)))
    shot_mix = next((item for item in aggregate if item.metric == "shot_mix_effect"), None)
    shot_making = next((item for item in aggregate if item.metric == "shot_conversion_effect"), None)
    if shot_mix and shot_making:
        larger = "shot-making" if abs(float(shot_making.value)) >= abs(float(shot_mix.value)) else "shot mix"
        summary += (f" Of the change in points per field-goal attempt, shot mix accounted for {float(shot_mix.value):+.3f} and "
                    f"shot-making for {float(shot_making.value):+.3f}; {larger} was the larger part. "
                    "This is descriptive accounting, not a causal estimate.")
        claims.append(Claim(claim_id=stable_id("claim", {"shot_accounting": shot_making.evidence_id}), claim_type=ClaimType.MEASURED,
            statement=(f"Shot mix contributed {float(shot_mix.value):+.3f} and shot-making {float(shot_making.value):+.3f} points per "
                       "field-goal attempt; the two parts reconcile to the overall change."),
            evidence_ids=[shot_mix.evidence_id, shot_making.evidence_id], confidence=_sample_confidence(shot_making.sample_size)))
    pattern = next((item for item in aggregate if item.metric == f"{primary.metric}_trend_pattern"), None)
    if pattern and pattern.context.get("classification"):
        summary += (f" Across aligned blocks of games the change was {pattern.context['classification']} "
                    f"({float(pattern.value):.0%} of blocks moved with it).")
    seasonal = [item for item in aggregate if item.metric == f"seasonal_{primary.metric}" and item.value is not None]
    if analysis_seasons and seasonal:
        def season_year(item):
            return int(item.context["season"]) if "season" in item.context else int(item.label.split(" ·", 1)[0])

        seasonal.sort(key=season_year)
        trajectory = ", ".join(f"{item.context.get('season_label') or item.label.split(' ·', 1)[0]}: {float(item.value):.3f}"
                               for item in seasonal)
        if any(path["reverses_direction"] for path in season_trajectories(seasonal)):
            summary += f" The path between those seasons was not steady: {trajectory}."
        missing_seasons = sorted(set(analysis_seasons) - {season_year(item) for item in seasonal})
        coverage_note = f" No usable recorded measurement for season IDs {missing_seasons}; these are gaps, not zeroes." if missing_seasons else ""
        claims.append(
            Claim(
                claim_id=stable_id("claim", {"metric": primary.metric, "seasons": analysis_seasons, "trajectory": trajectory}),
                claim_type=ClaimType.MEASURED,
                statement=f"Within the inclusive season range, recorded {primary.label} measured {trajectory}.{coverage_note}",
                evidence_ids=[item.evidence_id for item in seasonal],
                confidence=_sample_confidence(min(item.sample_size for item in seasonal)),
            )
        )
    role_priority = {"supporting_signal": 0, "counter_signal": 1, "primary_outcome": 2}
    supporting = sorted(
        [item for item in metrics if item.evidence_id != primary.evidence_id],
        key=lambda item: role_priority.get(str(item.context.get("analytical_role")), 3),
    )[:3]

    for item in supporting:
        claims.append(
            Claim(
                claim_id=stable_id("claim", {"metric": item.metric, "value": item.value}),
                claim_type=ClaimType.MEASURED,
                statement=f"{item.label} changed from {item.baseline_value:.3f} to {item.comparison_value:.3f}.",
                evidence_ids=[item.evidence_id],
                confidence=_sample_confidence(item.sample_size),
            )
        )
    if sport == "nba" and analysis_domain in {"lineups", "impact"}:
        lineup_units = sorted(
            (item for item in aggregate if item.metric == "lineup_unit"),
            key=lambda item: item.sample_size,
            reverse=True,
        )[:3]
        for item in lineup_units:
            status = str(item.context.get("status") or "observed")
            possessions = item.context.get("possessions") or item.context.get("minutes") or item.sample_size
            net_rating = item.context.get("net_rating")
            rating_text = f" at {float(net_rating):+.1f} net rating" if net_rating is not None else ""
            claims.append(
                Claim(
                    claim_id=stable_id("claim", {"lineup": item.evidence_id, "status": status}),
                    claim_type=ClaimType.MEASURED,
                    statement=(
                        f"{item.label.replace('Five-player unit: ', '')} was a {status} unit{rating_text} "
                        f"across {possessions:g} possessions."
                    ),
                    evidence_ids=[item.evidence_id],
                    confidence=_sample_confidence(item.sample_size),
                )
            )
    decompositions = [item for item in aggregate if item.metric.endswith("_decomposition")][:3]
    if decompositions:
        claims.append(
            Claim(
                claim_id=stable_id("claim", {"interpretation": [item.evidence_id for item in decompositions]}),
                claim_type=ClaimType.INTERPRETATION,
                statement=(
                    "The strongest situational contributors suggest the shift was connected to how efficiently the offense handled "
                    "specific contexts, not merely how often those contexts occurred."
                ),
                evidence_ids=[item.evidence_id for item in decompositions],
                confidence="medium",
            )
        )
    return SynthesisDraft(summary=summary, claims=claims)


def _head_to_head_fallback(subjects: tuple[str, str], aggregate: list[AggregateEvidence],
                           analysis_domain: str, analytical_context: dict[str, Any] | None = None) -> SynthesisDraft:
    first, second = subjects
    metrics = [item for item in aggregate if item.baseline_value is not None and item.comparison_value is not None]
    if not metrics:
        raise ValueError("head-to-head analysis produced no comparable metrics")
    # Season ranges lead with their latest season; the stable sort keeps metric order within a season.
    metrics.sort(key=lambda item: -int(item.context.get("season") or 0))

    def leader(item: AggregateEvidence) -> str | None:
        difference = float(item.value or 0)
        higher_is_better = _higher_is_better(item.metric, analytical_context)
        if difference == 0 or higher_is_better is None:
            return None
        return second if (difference > 0) == higher_is_better else first

    def sample(item: AggregateEvidence) -> int:
        return int(item.sample_size)

    primary = metrics[0]
    ahead = leader(primary)
    figures = f"{first} {float(primary.baseline_value):.3f}, {second} {float(primary.comparison_value):.3f}"
    summary = f"{ahead} led on {primary.label} ({figures})." if ahead else f"On {primary.label}, the measurements were {figures}."
    summary += (" Each value is that subject's own measurement over the same period; differences are gaps between "
                f"the two {'teams' if analysis_domain in {'passing', 'rushing', 'offense', 'defense'} else 'subjects'}, "
                "not changes over time.")
    claims = [
        Claim(
            claim_id=stable_id("claim", {"head_to_head": item.evidence_id}),
            claim_type=ClaimType.MEASURED,
            statement=(f"{item.label}: {first} {float(item.baseline_value):.3f}, {second} {float(item.comparison_value):.3f} "
                       f"(difference {float(item.value or 0):+.3f}{f'; {leader(item)} ahead' if leader(item) else ''})."),
            evidence_ids=[item.evidence_id],
            confidence=_sample_confidence(sample(item)),
        )
        for item in metrics[:4]
    ]
    return SynthesisDraft(summary=summary, claims=claims)


class EvidenceBoundAgent:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def synthesize(
        self,
        question: str,
        team: str,
        baseline: AnalysisWindow,
        comparison: AnalysisWindow,
        aggregate: list[AggregateEvidence],
        plays: list[PlayEvidence],
        analysis_seasons: list[int] | None = None,
        conversation_context: list[dict[str, str]] | None = None,
        analysis_domain: str = "passing",
        sport: str = "nfl",
        progress_callback: Callable[[str, float], None] | None = None,
        trace_metadata: dict[str, Any] | None = None,
        competition: str | None = None,
        analytical_context: dict[str, Any] | None = None,
        subjects: tuple[str, str] | None = None,
    ) -> tuple[SynthesisDraft, str | None, bool]:
        progress = 0.75
        progress_lock = Lock()

        def report_progress(message: str, target: float | None = None) -> None:
            nonlocal progress
            if progress_callback is None:
                return
            with progress_lock:
                progress = min(0.97, max(progress + 0.015 if target is None else target, progress))
                progress_callback(message, progress)

        report_progress("Organizing the validated evidence", 0.76)
        fallback = (_head_to_head_fallback(subjects, aggregate, analysis_domain, analytical_context) if subjects
                    else _fallback_synthesis(question, team, baseline, comparison, aggregate, analysis_seasons, conversation_context,
                                             analysis_domain, sport, competition, analytical_context))
        logger.debug(
            "synthesis_requested provider=%s aggregate_count=%d play_count=%d",
            self.settings.model_provider,
            len(aggregate),
            len(plays),
        )
        if self.settings.model_provider == "azure_foundry" and not self.settings.foundry_endpoint:
            logger.info("synthesis_fallback reason=model_not_configured provider=azure_foundry")
            report_progress("Writing the deterministic evidence report", 0.94)
            return fallback, None, True
        try:
            from deepagents import create_deep_agent
            from deepagents.backends import StateBackend
            from langchain.tools import tool
            from langchain_core.callbacks import BaseCallbackHandler

            provider = get_provider(self.settings.model_provider)
            resolved = provider.build(self.settings)
            conversational = (
                provider.build(
                    self.settings.model_copy(update={"reasoning_effort": self.settings.chat_reasoning_effort}),
                    self.settings.chat_model,
                ) if self.settings.chat_model else None
            )
            ledger, aggregate_payload, play_payload = _citation_ledger(aggregate, plays)
            synthesis_mode = _synthesis_mode(question, len(aggregate), conversation_context,
                                             (analytical_context or {}).get("follow_up_kind"))
            logger.debug(
                "citation_ledger_created aggregate_aliases=%d play_aliases=%d synthesis_mode=%s",
                len(aggregate_payload),
                len(play_payload),
                synthesis_mode,
            )
            response_model = _citation_response_model(list(ledger))
            allowed_citations = ", ".join(ledger)
            report_progress("Preparing the evidence brief for the analyst", 0.78)

            class SynthesisProgressHandler(BaseCallbackHandler):
                model_passes = 0

                def on_chat_model_start(self, *_args: Any, **_kwargs: Any) -> None:
                    messages = (
                        "Reviewing the analytical brief",
                        "Comparing the strongest performance signals",
                        "Examining situational context and counterexamples",
                        "Challenging the findings against the evidence",
                        "Continuing evidence review and refining the findings",
                    )
                    message = messages[min(self.model_passes, len(messages) - 1)]
                    self.model_passes += 1
                    report_progress(message)

                def on_tool_start(self, serialized: dict[str, Any], _input: str, **_kwargs: Any) -> None:
                    tool_name = str(serialized.get("name", ""))
                    messages = {
                        "inspect_analysis_context": "Checking metric definitions and recorded data coverage",
                        "inspect_aggregate_evidence": "Inspecting validated metrics and diagnostic cuts",
                        "inspect_representative_plays": "Reviewing representative plays and counterexamples",
                        "task": "Consulting a specialist sports analyst",
                    }
                    report_progress(messages.get(tool_name, "Running an evidence review step"))

            progress_handler = SynthesisProgressHandler()

            @tool
            def inspect_aggregate_evidence(metric: str | None = None, citation_keys: list[str] | None = None,
                                           limit: int = 60, offset: int = 0) -> str:
                """Return validated aggregate findings, optionally filtered by metric or exact citation keys."""
                requested = set(citation_keys or [])
                filtered = [
                    item
                    for item in aggregate_payload
                    if (not metric or metric.lower() in str(item.get("metric", "")).lower())
                    and (not requested or item["citation_key"] in requested)
                ]
                return json.dumps(filtered[max(0, offset):max(0, offset) + max(1, min(limit, 100))], indent=2, default=str)

            @tool
            def inspect_analysis_context() -> str:
                """Read metric definitions, selected scope and recorded source coverage before interpreting evidence."""
                from sports_analyst.analysis.discovery import metric_index

                return json.dumps({**(analytical_context or {"coverage": "unknown", "metric_definitions": []}),
                    "metric_index": metric_index(aggregate_payload), "aggregate_count": len(aggregate_payload),
                    "accounting_findings": [{key: row.get(key) for key in (
                        "metric", "label", "value", "baseline_value", "comparison_value", "unit", "citation_key")}
                        for row in aggregate_payload if row.get("context", {}).get("role") == "accounting_contribution"],
                    "retrieval": "Filter inspect_aggregate_evidence by metric or page with offset; default page is not all evidence."},
                    default=str)

            @tool
            def inspect_representative_plays(supporting: bool | None = None, citation_keys: list[str] | None = None, limit: int = 12) -> str:
                """Return representative plays, optionally filtered by support/counterexample status or citation keys."""
                requested = set(citation_keys or [])
                filtered = [
                    item
                    for item in play_payload
                    if (supporting is None or item.get("supporting") is supporting) and (not requested or item["citation_key"] in requested)
                ]
                return json.dumps(filtered[: max(1, min(limit, 25))], indent=2, default=str)

            tools: list[Any] = [inspect_analysis_context, inspect_aggregate_evidence, inspect_representative_plays]
            sport_label = {"nba": "NBA", "soccer": "Soccer", "nfl": "NFL", "cfb": "College Football"}.get(sport, sport.upper())
            sport_noun = {"nba": "basketball", "soccer": "soccer", "nfl": "football", "cfb": "college football"}.get(sport, sport)
            voice_guide = (
                NBA_ANALYST_VOICE_GUIDE if sport == "nba" else SOCCER_ANALYST_VOICE_GUIDE if sport == "soccer" else ANALYST_VOICE_GUIDE
            )
            if sport == "cfb":
                voice_guide = (
                    "Write as an experienced college-football analyst. Distinguish recorded game production, opportunity, opponent mix and "
                    "transfers; do not imply NFL-specific metric definitions. "
                    "Use available source-derived air-yard/YAC supporting evidence and play-context coverage when relevant. "
                    "Covered-play averages are not full-season measurements unless coverage is complete. Read provider_context and its "
                    "provenance for recorded play examples. "
                    "Provider-parsed direction and hurry flags are not tracking coordinates or verified box/rusher counts. "
                    "Tablet lineup templates and inferred assignments are presentation only, never evidence of an actual formation or "
                    "defensive scheme. "
                    "Completion probabilities and EP/WP are modeled; different cp_model surfaces must not be interpreted as a single "
                    "calibrated accuracy scale."
                )
            common = (
                "Use only the read-only evidence tools. Cite evidence_refs using only the exact citation_key values returned by "
                f"those tools. The only valid citation keys for this run are: {allowed_citations}. Numerical claims must be "
                f"measured; {sport_noun} explanations must be interpretation claims. Do not claim causality or invent players, schemes, "
                "injuries, citation keys, or evidence IDs. Every material assertion must be supported by the cited evidence.\n\n"
                + voice_guide
                + "\n\n"
                + analysis_guidance(sport, analysis_domain)
                + "\nRead inspect_analysis_context before interpreting metrics. Context metadata is not a citation; cite actual evidence "
                "records. Read the complete metric_index: missing from a default page does not mean missing evidence. "
                "Existing accounting_findings override any planner assertion that those contributions were not calculated. "
                "If calculation_stage_status is failed, state the answer is partial and distinguish execution failure from unavailable data."
            )
            if sport == "soccer" and competition:
                common += f" Competition code: {competition}. Use match and season terminology, not plays or weeks."
            if subjects:
                common += "\n\n" + HEAD_TO_HEAD_CONTRACT.format(first=subjects[0], second=subjects[1])
            if analysis_seasons:
                common += (
                    f" This is an inclusive full-season range containing {analysis_seasons}; compare recorded matches, "
                    "and do not infer a season-by-season trend without intermediate-season measurements."
                    if sport == "soccer"
                    else f" This is an inclusive full-season range containing {analysis_seasons}. Discuss intermediate seasons only when "
                    "their measurements are present; otherwise describe an endpoint comparison, not a continuous trajectory. "
                    "Selected scope does not establish source completeness."
                )
            if conversation_context:
                common += (
                    " This is a follow-up in an existing investigation thread. Use the prior conversation only as context, answer the "
                    "new question directly, and ground all new claims in this run's evidence. Prior conversation: "
                    f"{json.dumps(conversation_context, default=str)}"
                )
            available_subagents = [
                {
                    "name": "efficiency-analyst",
                    "description": f"Diagnoses {analysis_domain} efficiency and production changes.",
                    "system_prompt": (
                        "Act as the lead performance analyst. Identify the strongest answer to the question, determine which changes "
                        "are practically meaningful, and distinguish the main signal from secondary or contradictory indicators. "
                        "Return a prioritized analytical read for the coordinating analyst.\n\n" + common
                    ),
                    "tools": tools,
                    "model": resolved.chat_model,
                },
                {
                    "name": "situational-analyst",
                    "description": "Examines contextual split contributions.",
                    "system_prompt": (
                        f"Act as a situational {sport_noun} analyst. Determine where the change occurred, whether it came from usage "
                        f"mix or "
                        "performance within situations, and whether weekly, opponent, player, or game-level context strengthens or "
                        "weakens the apparent explanation. Do not force a mechanism when the evidence is only descriptive.\n\n" + common
                    ),
                    "tools": tools,
                    "model": resolved.chat_model,
                },
                {
                    "name": "evidence-reviewer",
                    "description": "Challenges claims and verifies citations.",
                    "system_prompt": (
                        f"Act as a skeptical senior {sport_noun} editor. Challenge unsupported explanations, check that the cited "
                        f"evidence "
                        "actually supports each sentence, remove redundant metric recitation, and recommend the clearest defensible "
                        "wording. Preserve useful uncertainty and counterevidence.\n\n" + REVIEW_CONTRACT + "\n\n" + common
                    ),
                    "tools": tools,
                    "model": resolved.chat_model,
                },
            ]
            subagents = (
                []
                if synthesis_mode == "direct"
                else [available_subagents[0], available_subagents[2]] if synthesis_mode == "reviewed" else available_subagents
            )
            coordinator_instruction = (
                "Answer directly from the evidence tools and produce the final report."
                if synthesis_mode == "direct"
                else "Delegate diagnosis and review as useful, then write the final report."
            )
            agent_arguments: dict[str, Any] = dict(
                model=resolved.chat_model,
                tools=tools,
                system_prompt=(
                    (f"You coordinate a head-to-head {sport_label} comparison of {subjects[0]} and {subjects[1]} over "
                     f"{baseline.model_dump()}. " if subjects else
                     f"You coordinate an {sport_label} analysis for {team}, comparing {baseline.model_dump()} with "
                     f"{comparison.model_dump()}. ")
                    + f"{coordinator_instruction} Write the result worded the way an experienced, "
                    f"knowledgeable, and polished expert analyst would — not a transcript of the specialists and not a metric dump. "
                    f"Build a clear hierarchy: answer, supported explanation (or what remains unresolved), qualification, "
                    f"then supporting detail. The reader should "
                    f"understand both what changed and why the available {sport_noun} evidence makes that interpretation reasonable.\n\n"
                    "For phase-contribution questions use epa_phase_contribution evidence when supplied. Its categories are exclusive: "
                    "turnovers override sacks, passing and rushing. Values are category EPA divided by ALL qualifying offensive plays, "
                    "not category EPA/play. Rank contributions in the direction of the overall change; do not rank raw rate deltas. "
                    "Derived arithmetic marked arithmetic_only has not established statistical meaning or causal attribution. "
                    "sandbox_computation evidence (validation sandbox_reexecuted) came from model-written code over raw recorded "
                    "rows: say it is a supplementary calculation, never present it as a sport metric or as host-verified. "
                    "For a growth or change question, prioritize the measured conclusion, supported contributors or associations, "
                    "and material counterevidence. Discuss stability using sport-appropriate intervals only when measured. "
                    "Do not force a causal driver, ruled-out alternative, or fixed number of limitations.\n\n"
                    + REVIEW_CONTRACT
                    + "\n\n"
                    + common
                ),
                response_format=response_model,
                backend=StateBackend(),
                name="open-sports-analyst",
            )
            if subagents:
                agent_arguments["subagents"] = subagents
            agent = create_deep_agent(**agent_arguments)
            invocation_metadata: dict[str, Any] = {
                **(trace_metadata or {}),
                "sport": sport,
                "analysis_domain": analysis_domain,
                "provider": self.settings.model_provider,
                "model_id": resolved.model_id,
                "analysis_model_id": resolved.model_id,
                "chat_model_id": conversational.model_id if conversational else resolved.model_id,
                "synthesis_mode": synthesis_mode,
                "prompt_fingerprint": prompt_fingerprint(),
            }
            invocation_tags = [
                "open-sports-analyst",
                f"sport:{sport}",
                f"domain:{analysis_domain}",
                f"provider:{self.settings.model_provider}",
            ]

            def invoke(prompt: str) -> BaseModel:
                # noinspection bad-argument-type
                response = agent.invoke(
                    {"messages": [{"role": "user", "content": prompt}]},
                    config={
                        "callbacks": [progress_handler],
                        "run_name": "open-sports-analyst.synthesis",
                        "metadata": invocation_metadata,
                        "tags": invocation_tags,
                    },
                )
                structured = response.get("structured_response")
                return structured if isinstance(structured, response_model) else response_model.model_validate(structured)

            try:
                logger.info("model_synthesis_started model_id=%s citation_aliases=%d", resolved.model_id, len(ledger))
                aliased_draft = invoke(
                    f"The user's analytical question is {json.dumps(question)}. Synthesize and verify an answer that directly "
                    "addresses that question. Write a concise, natural analyst's read with a clear thesis, prioritized findings, and "
                    f"calibrated {sport_noun} interpretation. Use evidence_refs with exact citation keys from the tools."
                )
            except Exception as citation_error:
                if not _is_citation_error(citation_error):
                    raise
                logger.warning(
                    "model_synthesis_citation_retry model_id=%s error_type=%s",
                    resolved.model_id,
                    type(citation_error).__name__,
                )
                aliased_draft = invoke(
                    f"Repair the prior synthesis while directly answering {json.dumps(question)}. Re-inspect the evidence tools and "
                    "use only these exact evidence_refs: "
                    f"{allowed_citations}. Do not write or infer canonical evidence IDs."
                )
            report_progress("Validating every finding and citation", 0.94)
            resolved_draft = _resolve_citation_draft(aliased_draft, ledger)
            expected = [set(ids) for entry in (analytical_context or {}).get("question_coverage_reviews", [])
                        for ids in (entry.get("review") or {}).get("evidence_by_objective", {}).values() if ids]
            cited = {key for claim in resolved_draft.claims for key in claim.evidence_ids}
            if any(not keys.intersection(cited) for keys in expected):
                repaired = invoke("The draft omitted evidence supporting one or more answered question objectives. "
                    "Read inspect_analysis_context, metric_index and the question coverage review. Retrieve those metrics and "
                    "answer the objectives using their evidence; do not claim the measurements are absent. "
                    f"Question: {json.dumps(question)}. Use these exact citation keys: {allowed_citations}.")
                resolved_draft = _resolve_citation_draft(repaired, ledger)
                cited = {key for claim in resolved_draft.claims for key in claim.evidence_ids}
                if any(not keys.intersection(cited) for keys in expected):
                    raise ValueError("Report still omits measured evidence required by the question review")
            if conversational:
                report_progress("Polishing the analyst's response", 0.955)
                try:
                    message = _formulate_user_message(
                        conversational.chat_model,
                        question,
                        resolved_draft,
                        sport,
                        bool(conversation_context),
                        conversation_context=conversation_context,
                        config={
                            "run_name": "open-sports-analyst.conversation-message",
                            "metadata": {
                                **invocation_metadata,
                                "model_id": conversational.model_id,
                                "model_role": "conversation",
                            },
                            "tags": [*invocation_tags, "role:conversation"],
                        },
                    )
                    resolved_draft = resolved_draft.model_copy(update={"summary": message})
                    logger.info(
                        "conversation_message_completed analysis_model_id=%s chat_model_id=%s follow_up=%s",
                        resolved.model_id,
                        conversational.model_id,
                        bool(conversation_context),
                    )
                except Exception as message_error:
                    api_key = self.settings.foundry_api_key
                    detail = scrub(" ".join(str(message_error).split()),
                                   (api_key.get_secret_value() if api_key else None,))[:500]
                    logger.warning(
                        "conversation_message_fallback chat_model_id=%s error_type=%s detail=%s",
                        conversational.model_id,
                        type(message_error).__name__,
                        detail,
                    )
            report_progress("Finalizing the evidence-linked report", 0.97)
            logger.info("model_synthesis_completed model_id=%s claims=%d", resolved.model_id, len(resolved_draft.claims))
            return resolved_draft, resolved.model_id, False
        except Exception as error:
            api_key = self.settings.foundry_api_key
            detail = scrub(" ".join(str(error).split()), (api_key.get_secret_value() if api_key else None,))[:500]
            logger.warning("model_synthesis_fallback error_type=%s detail=%s", type(error).__name__, detail)
            return fallback, None, True
