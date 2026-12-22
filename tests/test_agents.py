import json
from types import SimpleNamespace

import pytest

from sports_analyst.analysis.agents import (
    EvidenceBoundAgent,
    SynthesisDraft,
    _citation_ledger,
    _citation_response_model,
    _fallback_synthesis,
    _formulate_user_message,
    _higher_is_better,
    _resolve_citation_draft,
)
from sports_analyst.analysis.calculations import conversation_brief
from sports_analyst.analysis.instructions import analysis_guidance, domain_guidance, evidence_brief, season_trajectories
from sports_analyst.analysis.prompt_fingerprint import prompt_fingerprint
from sports_analyst.config import Settings
from sports_analyst.models import AggregateEvidence, AnalysisWindow, Claim, ClaimType, DatasetManifest, MetricDefinition, PlayEvidence


def aggregate_evidence() -> AggregateEvidence:
    return AggregateEvidence(
        evidence_id="evidence-canonical-aggregate",
        metric="epa_per_dropback",
        label="EPA per dropback",
        value=0.1,
        baseline_value=0.0,
        comparison_value=0.1,
        sample_size=100,
        row_set_sha256="rows",
        dataset_manifest_ids=["dataset-1"],
        tool_execution_id="execution-1",
    )


def play_evidence() -> PlayEvidence:
    return PlayEvidence(
        evidence_id="evidence-canonical-play",
        season=2025,
        game_id="2025_01_KC_BUF",
        play_id=42,
        team="KC",
        description="Completed pass for 20 yards.",
        dataset_manifest_id="dataset-1",
    )


def test_citation_ledger_hides_canonical_ids_and_resolves_aliases() -> None:
    ledger, aggregates, plays = _citation_ledger([aggregate_evidence()], [play_evidence()])
    assert ledger == {"E1": "evidence-canonical-aggregate", "P1": "evidence-canonical-play"}
    assert aggregates[0]["citation_key"] == "E1"
    assert plays[0]["citation_key"] == "P1"
    assert "evidence_id" not in aggregates[0]
    assert "evidence_id" not in plays[0]

    response_model = _citation_response_model(list(ledger))
    draft = response_model.model_validate(
        {
            "summary": "KC improved.",
            "claims": [
                {
                    "claim_type": "measured",
                    "statement": "EPA per dropback improved.",
                    "evidence_refs": ["E1"],
                    "confidence": "high",
                }
            ],
        }
    )
    resolved = _resolve_citation_draft(draft, ledger)
    assert resolved.claims[0].evidence_ids == ["evidence-canonical-aggregate"]






@pytest.mark.parametrize("sport,follow_up", [("nfl", False), ("nba", True), ("soccer", True), ("cfb", True)])
def test_chat_model_only_rewords_the_completed_analytical_summary(sport, follow_up) -> None:
    class Formatter:
        def __init__(self) -> None:
            self.messages = None
            self.config = None

        def invoke(self, messages, config=None):
            self.messages = messages
            self.config = config
            return {"message": "KC's efficiency improved, though the evidence remains descriptive."}

    class ChatModel:
        def __init__(self) -> None:
            self.formatter = Formatter()

        def invoke(self, messages, config=None):
            return self.formatter.invoke(messages, config)

    claim = Claim(
        claim_id="claim-1",
        claim_type=ClaimType.MEASURED,
        statement="EPA per dropback improved from 0.01 to 0.08.",
        evidence_ids=["evidence-1"],
        confidence="high",
    )
    draft = SynthesisDraft(summary="Analytical draft.", claims=[claim])
    model = ChatModel()

    message = _formulate_user_message(
        model,
        "Why did efficiency improve?",
        draft,
        sport,
        follow_up,
        config={"run_name": "conversation-message"},
        conversation_context=[{"question": f"Prior question {index}", "summary": "Prior wording, not evidence."} for index in range(8)],
    )

    assert message.startswith("KC's efficiency improved")
    assert model.formatter.config == {"run_name": "conversation-message"}
    payload = model.formatter.messages[1]["content"]
    assert "Analytical draft." in payload
    assert "EPA per dropback improved from 0.01 to 0.08." in payload
    assert "evidence-1" not in payload
    context = json.loads(payload)["conversation_context"]
    assert len(context) == 6 and context[0]["question"] == "Prior question 2"
    assert Settings(_env_file=None, chat_model="writer-model").chat_model == "writer-model"
    instructions = model.formatter.messages[0]["content"]
    assert "measured-versus-interpretive" in instructions
    assert "partial sample into a full season" in instructions
    assert "not a source of verified facts" in instructions
    assert "Do not end every" in instructions
    assert "Never claim to" in instructions
    assert "all material qualifications" in instructions
    assert ("Answer the follow-up directly" if follow_up else "concise opening summary") in instructions


@pytest.mark.parametrize("sport,domain,question,specific_rule", [
    ("nfl", "receiving", "Why did receiving improve despite fewer targets? Did separation improve?", "does not prove separation"),
    ("nba", "defense", "Does a better lineup rating prove this player improved defensive assignments?", "not isolated player impact"),
    ("soccer", "scoring", "Why did goals rise while xG fell? Does possession prove better pressing?", "same covered matches"),
    ("cfb", "quarterback", "Did this transfer improve or just face different opponents?", "FBS/FCS schedule composition"),
])
@pytest.mark.parametrize("chat_effort", [None, "low", "", "none"])
def test_sport_analysis_contract_and_coverage_reach_every_agent(sport, domain, question, specific_rule, chat_effort, monkeypatch):
    """Exercise the real synthesis/tool boundary, without paid model calls."""
    import deepagents

    primary = aggregate_evidence().model_copy(update={
        "unit": "rate", "sample_size": 8,
        "caveats": ["Baseline 100 observations; comparison 8. Missing values excluded."],
        "context": {"baseline_sample": 100, "comparison_sample": 8, "analytical_role": "primary_outcome"}})
    counter = primary.model_copy(update={"evidence_id": "counter", "metric": "counter_metric",
        "baseline_value": 0.5, "comparison_value": 0.4, "value": -0.1,
        "context": {"analytical_role": "counter_signal"}})
    missing = primary.model_copy(update={"evidence_id": "missing", "metric": "unavailable_metric",
        "baseline_value": None, "comparison_value": None, "value": None,
        "sample_size": 0, "caveats": ["Not recorded; must not be estimated."]})
    definition = MetricDefinition(value=primary.metric, label=primary.label, category=domain,
        description="Observed rate", formula="sum(value) / qualifying observations",
        qualifying_plays="Recorded observations only", interpretation="Descriptive association",
        limitations=["Not opponent-adjusted"])
    manifest = DatasetManifest(manifest_id="dataset-1", sport=sport, season=2025,
        source_url="https://example.com/source", sha256="hash", row_count=1000, columns=[],
        package_version="test", local_path="unused.parquet", coverage={"completed_matches": 4, "expected_matches": 10})
    brief = evidence_brief([primary, counter, missing], [definition], [manifest], {"sport": sport, "subject": {"type": "player"}})
    brief["question_coverage_reviews"] = [{"review": {"evidence_by_objective": {"0": [primary.evidence_id]}}}]
    captured = {}

    def build_agent(**kwargs):
        captured.update(kwargs)
        class Agent:
            def invoke(self, _request, config):
                captured["config"] = config
                captured["invocations"] = captured.get("invocations", 0) + 1
                tool_map = {tool.name: tool for tool in kwargs["tools"]}
                context = json.loads(tool_map["inspect_analysis_context"].invoke({}))
                assert context["sources"][0]["coverage"]["completed_matches"] == 4
                assert context["metric_definitions"][0]["limitations"] == ["Not opponent-adjusted"]
                assert "counter_metric" in context["undefined_metrics"]
                assert context["aggregate_count"] == 3
                assert {item["metric"] for item in context["metric_index"]} == {
                    primary.metric, "counter_metric", "unavailable_metric"}
                later = json.loads(tool_map["inspect_aggregate_evidence"].invoke({"offset": 2, "limit": 1}))
                assert len(later) == 1 and later[0]["metric"] == "unavailable_metric"
                evidence = json.loads(tool_map["inspect_aggregate_evidence"].invoke({}))
                assert evidence[0]["sample_size"] == 8
                assert evidence[0]["context"]["baseline_sample"] == 100
                assert evidence[1]["context"]["analytical_role"] == "counter_signal"
                assert evidence[2]["baseline_value"] is None and evidence[2]["sample_size"] == 0
                return {"structured_response": kwargs["response_format"].model_validate({
                    "summary": "The observed rate changed, but coverage and unequal samples limit interpretation.",
                    "claims": [{"claim_type": "measured", "statement": "The rate changed from 0.0 to 0.1.",
                                "evidence_refs": ["E2" if captured["invocations"] == 1 else "E1"], "confidence": "low"}]})}
        return Agent()

    monkeypatch.setattr(deepagents, "create_deep_agent", build_agent)
    builds = []

    def build_model(**kwargs):
        model = SimpleNamespace(invoke=lambda messages, config=None: SimpleNamespace(
            content=[{"type": "text", "text": "The rate improved; unequal coverage limits interpretation."}]))
        builds.append((kwargs, model))
        return model

    # Inspect actual provider options without any network/model invocation.
    monkeypatch.setattr("langchain_openai.ChatOpenAI", build_model)
    if chat_effort is None:
        monkeypatch.delenv("CHAT_REASONING_EFFORT", raising=False)
    else:
        monkeypatch.setenv("CHAT_REASONING_EFFORT", chat_effort)
    settings = Settings(_env_file=None, model="analysis-model", chat_model="wording-model", reasoning_effort="high",
        foundry_endpoint="https://example.com/openai/v1/", foundry_api_key="offline-test")
    draft, model_id, fallback = EvidenceBoundAgent(settings).synthesize(
        question, "selected-player", AnalysisWindow(season=2024), AnalysisWindow(season=2025),
        [primary, counter, missing], [play_evidence()], analysis_seasons=[2024, 2025],
        sport=sport, analysis_domain=domain, analytical_context=brief)
    assert not fallback and model_id == "azure_foundry:analysis-model"
    assert len(builds) == 2
    assert builds[0][0]["model"] == "analysis-model" and builds[0][0]["reasoning"] == {"effort": "high"}
    assert builds[1][0]["model"] == "wording-model"
    assert builds[1][0].get("reasoning") == ({"effort": chat_effort} if chat_effort else None)
    assert settings.reasoning_effort == "high"
    assert draft.summary == "The rate improved; unequal coverage limits interpretation."
    assert draft.claims[0].evidence_ids == [primary.evidence_id]
    assert captured["invocations"] == 2  # Repair an objective omitted by the first draft.
    assert captured["model"] is builds[0][1]
    assert all(item["model"] is builds[0][1] for item in captured.get("subagents", []))
    for prompt in [captured["system_prompt"], *[item["system_prompt"] for item in captured.get("subagents", [])]]:
        assert specific_rule in prompt
        assert "Missing is not zero" in prompt
        assert "unequal samples" in prompt
        assert "Representative events illustrate" in prompt
        assert "intermediate seasons" in prompt.lower()
        assert "not an arbitrary finding count" in prompt
        assert "whether a material contradiction was" in prompt
        assert "do not invent a threshold" in " ".join(prompt.lower().split())
    assert "Verify every material sentence" in captured["system_prompt"]
    assert captured["config"]["metadata"]["prompt_fingerprint"] == prompt_fingerprint()
    assert "prompt_version" not in brief and "prompt_fingerprint" not in brief


def seasonal(season: int, value: float, metric: str = "seasonal_epa_per_play") -> AggregateEvidence:
    return AggregateEvidence(
        evidence_id=f"evidence-{metric}-{season}", metric=metric, label=f"{season} · EPA/play", value=value,
        sample_size=1000, row_set_sha256="rows", dataset_manifest_ids=["dataset-1"], tool_execution_id="execution-1",
    )


def test_season_trajectories_flag_a_reversal_hidden_by_the_endpoints():
    reversal = season_trajectories([seasonal(2025, 0.079), seasonal(2023, -0.049), seasonal(2024, -0.082)])
    assert reversal == [{
        "metric": "epa_per_play", "label": "EPA/play", "unit": None, "reverses_direction": True,
        "path": [{"season": 2023, "value": -0.049}, {"season": 2024, "value": -0.082}, {"season": 2025, "value": 0.079}],
    }]
    steady = [seasonal(2023, 0.01, "seasonal_success"), seasonal(2024, 0.02, "seasonal_success"), seasonal(2025, 0.03, "seasonal_success")]
    assert season_trajectories(steady)[0]["reverses_direction"] is False
    assert season_trajectories(steady[:2]) == []
    assert evidence_brief(steady, [], [])["season_trajectories"][0]["metric"] == "success"


def test_fallback_summary_reports_a_reversal_instead_of_only_the_endpoints():
    primary = aggregate_evidence().model_copy(update={"metric": "epa_per_play", "label": "EPA/play", "value": 0.128,
                                                      "baseline_value": -0.049, "comparison_value": 0.079})
    draft = _fallback_synthesis("What changed?", "CHI", AnalysisWindow(season=2023), AnalysisWindow(season=2025),
                                [primary, seasonal(2023, -0.049), seasonal(2024, -0.082), seasonal(2025, 0.079)],
                                [2023, 2024, 2025], analysis_domain="offense")
    assert "not steady: 2023: -0.049, 2024: -0.082, 2025: 0.079" in draft.summary


@pytest.mark.parametrize("sport", ["nba", "soccer"])
def test_football_defense_guidance_never_reaches_another_sport(sport):
    guidance = analysis_guidance(sport, "defense")
    for football_term in ("tackles", "sacks", "EPA and success rate allowed", "rusher"):
        assert football_term not in domain_guidance(sport, "defense")
    assert "lower is better" in " ".join(guidance.split())
    assert domain_guidance(sport, "quarterback") == ""
    # Shared, sport-neutral guidance is still inherited.
    assert domain_guidance(sport, "usage").startswith("Usage:")


def test_nfl_ball_carrier_reports_receive_rushing_guidance():
    assert domain_guidance("nfl", "running") == domain_guidance("nfl", "rushing") != ""
    assert "tackles" in domain_guidance("nfl", "defense")
    assert "ESPN's defensive box score" in domain_guidance("cfb", "defense")


def test_metric_definition_direction_overrides_the_shared_tables():
    assert _higher_is_better("epa_per_dropback") is True
    assert _higher_is_better("sack_rate") is False
    assert _higher_is_better("xga_per_match") is None
    context = {"metric_definitions": [{"value": "xga_per_match", "higher_is_better": False},
                                      {"value": "air_yards", "higher_is_better": None}]}
    assert _higher_is_better("xga_per_match", context) is False
    assert _higher_is_better("air_yards", context) is None
    conceded = aggregate_evidence().model_copy(update={
        "metric": "xga_per_match", "label": "xG against per match", "baseline_value": 1.4, "comparison_value": 1.1, "value": -0.3})
    arguments = ("Did the defense improve?", "ARS", AnalysisWindow(season=2024), AnalysisWindow(season=2025), [conceded])
    assert "changed from" in _fallback_synthesis(*arguments, analysis_domain="defense", sport="soccer").summary
    described = _fallback_synthesis(*arguments, analysis_domain="defense", sport="soccer", analytical_context=context)
    assert "improved from" in described.summary


def test_planner_history_is_bounded_and_marked_as_unverified():
    assert conversation_brief(None) is None and conversation_brief([]) is None
    turns = [{"question": f"Question {index}", "summary": "x" * 5000} for index in range(9)]
    brief = conversation_brief(turns)
    assert "not verified evidence" in brief
    assert "Question 2" not in brief and "Question 3" in brief and "Question 8" in brief
    assert "x" * 1501 not in brief


@pytest.mark.parametrize("module,name,key", [
    ("sports_analyst.analysis.instructions", "SPORT_GUIDANCE", "nba"),
    ("sports_analyst.analysis.agents", "SOCCER_ANALYST_VOICE_GUIDE", None),
])
def test_prompt_fingerprint_changes_whenever_prompt_text_changes(module, name, key, monkeypatch):
    import importlib

    original = prompt_fingerprint()
    assert original.startswith("prompts-") and len(original) == len("prompts-") + 12
    target = importlib.import_module(module)
    value = getattr(target, name)
    changed = {**value, key: value[key] + " One more rule."} if key else value + " One more rule."
    monkeypatch.setattr(target, name, changed)
    prompt_fingerprint.cache_clear()
    try:
        assert prompt_fingerprint() != original
        monkeypatch.setattr(target, name, value)
        prompt_fingerprint.cache_clear()
        assert prompt_fingerprint() == original
    finally:
        prompt_fingerprint.cache_clear()


def test_supporting_evidence_reads_better_or_worse_from_what_the_row_measures(caplog):
    from sports_analyst.analysis.agents import _note_undirected, change_annotations

    def read(metric, before=0.2, after=0.3, value=None, side=None, sport="nfl"):
        row = {"metric": metric, "baseline_value": before, "comparison_value": after, "unit": "rate", "sample_size": 50,
               "value": after - before if value is None else value, "context": {"side": side} if side else {}}
        return change_annotations(row, {"scope": {"sport": sport}})["direction"]

    _note_undirected.cache_clear()
    with caplog.at_level("DEBUG", logger="sports_analyst.agents"):
        assert read("situational_epa_per_play__down") == "improved"
        assert read("situational_epa_per_play_allowed__down") == read("change_point_epa_per_play_allowed") == "declined"
        assert read("ftn_is_drop") == read("pfr_passing_times_pressured_pct") == "declined"
        assert read("pfr_defense_def_pressures") == "improved"
        # The same metric reads the other way in a defensive report, and not at all when the side was never recorded.
        assert read("ftn_is_interception_worthy", side="offense") == "declined"
        assert read("ftn_is_interception_worthy", side="defense") == "improved"
        assert read("epa_phase_contribution", side="defense") == "declined"
        assert read("ftn_is_interception_worthy") is None
        # A contribution can fall while the efficiency beside it rises, and a player without plays has no starting point.
        assert read("epa_per_play__down_decomposition") == "improved"
        assert read("epa_per_play__down_decomposition", value=-0.01) is None
        assert read("player_epa_per_opportunity", before=0.0) is None
        assert read("play_mix_down") is read("ftn_is_motion") is read("air_yards") is None
        # A defensive basketball report splits the opponents' shooting; venue splits are always the subject's own.
        assert read("situational_effective_fg_pct__score_state", side="defense", sport="mbb") == "declined"
        assert read("situational_effective_fg_pct__score_state", side="offense", sport="nba") == "improved"
        assert read("situational_effective_fg_pct__home_away", sport="nba") == "improved"
        assert read("defensive_rating_change_point", sport="nba") == read("usage_turnovers_per_game", sport="nba") == "declined"
        assert read("win_pct_game_range", sport="nba") is read("shot_zone_share", sport="nba") is None
        assert read("rushing_yards", sport="cfb") is read("possession_pct", sport="soccer") is None
        assert not caplog.records
        assert read("brand_new_metric") is None
    assert "brand_new_metric" in caplog.text


def test_evidence_rows_carry_direction_and_claims_are_capped_by_sample():
    from sports_analyst.analysis.agents import change_annotations

    allowed = aggregate_evidence().model_copy(update={"metric": "success_rate_allowed", "unit": "rate", "value": -0.04,
                                                      "baseline_value": 0.46, "comparison_value": 0.42, "sample_size": 6})
    row = change_annotations(allowed)
    assert row["direction"] == "improved" and row["pp_change"] == -4.0 and row["sample_confidence"] == "low"
    assert row["display"] == "46.0% to 42.0% (-4.0 pp)"
    assert change_annotations(allowed, subjects=("CHI", "DET"))["leader"] == "DET"
    assert change_annotations(allowed.model_copy(update={"metric": "league_rank_x", "unit": "rank (1 is best)"}))["direction"] == "improved"
    ledger, payload, _ = _citation_ledger([allowed], [])
    assert payload[0]["direction"] == "improved"
    response_model = _citation_response_model(list(ledger))
    draft = response_model.model_validate({"summary": "Better.", "claims": [
        {"claim_type": "measured", "statement": "Allowed success fell to 42%.", "evidence_refs": ["E1"], "confidence": "high"}]})
    caps = {row["citation_key"]: row["sample_confidence"] for row in payload}
    assert _resolve_citation_draft(draft, ledger, caps).claims[0].confidence == "low"


def test_claim_review_narrows_removes_and_never_empties_the_report():
    from sports_analyst.analysis.agents import review_claims

    claims = [Claim(claim_id=f"c{index}", claim_type=ClaimType.MEASURED, statement=text, evidence_ids=["e1"], confidence="high")
              for index, text in enumerate(["EPA rose 0.1 because of the new coordinator.", "Passing collapsed."])]
    draft = SynthesisDraft(summary="EPA rose.", claims=claims)

    def reviewer(reply):
        return SimpleNamespace(invoke=lambda messages, config=None: SimpleNamespace(content=json.dumps(reply)))

    revised, notes = review_claims(reviewer({"verdicts": [
        {"claim": 1, "verdict": "narrow", "statement": "EPA rose 0.1, consistent with a scheme change.", "confidence": "medium"},
        {"claim": 2, "verdict": "remove", "reason": "unsupported"}]}), "Why?", draft, {"e1": {"value": 0.1}}, None, "nfl")
    assert [claim.statement for claim in revised.claims] == ["EPA rose 0.1, consistent with a scheme change."]
    assert revised.claims[0].confidence == "medium" and "removed=2" in notes
    kept, notes = review_claims(reviewer({"verdicts": [{"claim": 1, "verdict": "remove"}, {"claim": 2, "verdict": "remove"}]}),
                                "Why?", draft, {}, None, "nfl")
    assert kept == draft and notes == ["all_removed_kept_original"]


def test_claim_review_groups_long_drafts_and_settles_the_summary_once():
    from sports_analyst.analysis.agents import _claim_groups, review_claims

    assert [_claim_groups(count) for count in (1, 3, 7)] == [[[1]], [[1, 2, 3]], [[1, 2, 3], [4, 5], [6, 7]]]
    assert sorted(number for group in _claim_groups(12) for number in group) == list(range(1, 13))
    draft = SynthesisDraft(summary="All five rose.", claims=[
        Claim(claim_id=f"c{index}", claim_type=ClaimType.MEASURED, statement=f"Finding {index}.", evidence_ids=["e1"], confidence="high")
        for index in range(1, 6)])
    failures = [TimeoutError("one slow group")]
    payloads = []

    def invoke(messages, config=None):
        payload = json.loads(messages[1]["content"])
        payloads.append(payload)
        if "changes" in payload:
            return SimpleNamespace(content=json.dumps({"summary": "Four rose."}))
        numbers = [item["claim"] for item in payload["claims"]]
        if 4 in numbers and failures:
            raise failures.pop()
        # A verdict on another group's claim is ignored.
        return SimpleNamespace(content=json.dumps({"summary": "Partial view.", "verdicts": [
            {"claim": 5, "verdict": "remove", "reason": "unsupported"}, {"claim": 1, "verdict": "keep"}]}))

    context = {"metric_definitions": [{"value": "success_rate", "description": "x"}, {"value": "cpoe", "description": "y"}]}
    revised, notes = review_claims(SimpleNamespace(invoke=invoke), "Why?", draft, {"e1": {"metric": "seasonal_success_rate"}},
                                   None, "nfl", analytical_context=context)
    assert [claim.claim_id for claim in revised.claims] == ["c1", "c2", "c3", "c4"]
    assert revised.summary == "Four rose." and notes == ["removed=5", "summary_revised"]
    groups = [payload for payload in payloads if "changes" not in payload]
    assert all(len(payload["claims"]) + len(payload["other_claims"]) == 5 for payload in groups)
    assert [item["value"] for item in groups[0]["reference"]["metric_definitions"]] == ["success_rate"]
