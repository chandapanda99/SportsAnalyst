export type SpecialTeamsContext = {
  kind: 'field_goal' | 'extra_point' | 'punt' | 'kickoff';
  kicking_team?: string | null; receiving_team?: string | null; kicker?: string | null; returner?: string | null;
  start_yards_to_goal?: number | null; landing_yards_to_goal?: number | null; end_yards_to_goal?: number | null;
  kick_distance?: number | null; return_yards?: number | null; result?: string | null;
  blocked?: boolean | null; touchback?: boolean | null; fair_catch?: boolean | null; out_of_bounds?: boolean | null;
  downed?: boolean | null; onside?: boolean | null; own_recovery?: boolean | null; return_touchdown?: boolean | null;
  no_play?: boolean | null; source?: string | null;
};
export type CFBParticipant = {
  athlete_id: string; name?: string | null; position?: string | null; role: string; team_id?: string | null;
  identity_source?: string; team_source?: string | null;
  position_id?: string | null; position_source?: string | null; name_source?: string | null;
};
export type CFBGameRosterPlayer = {
  athlete_id: string; team_id: string; name?: string | null; position?: string | null;
  starter: boolean; did_not_play?: boolean; jersey?: string; identity_source?: string;
  /** Has a line in the ESPN game box score: played in the game, not necessarily on the field for a given snap. */
  played_in_game?: boolean; box_score_activity?: number; roster_listed?: boolean; position_source?: string | null;
};
export type CFBAttributionConflict = {
  role: string; source: string; basis: string;
  recorded_athlete_id: string; recorded_name?: string | null; recorded_team_id?: string | null;
  box_score_athlete_id?: string | null; box_score_name?: string | null; box_score_team_id?: string | null;
};
export type CFBTeamContext = {
  id: string; name: string; abbreviation?: string | null; side?: string; color: string; alternate_color?: string; logo?: string | null;
};
export type CFBRecordedPlay = {
  secondary_coverage_json?: string | null;
  source_inputs_json?: string | null;
  resolution_version?: string | null;
  model_identity?: string | null;
  source_provenance_json?: string | null;
  provider_context_json?: string | null; end_down?: number | null; end_distance?: number | null;
  air_yards?: number | null; yards_after_catch?: number | null; air_yards_to_endzone?: number | null;
  pass_direction?: string | null; rush_direction?: string | null; pass_depth?: string | null;
  air_yards_source?: string | null; yards_after_catch_source?: string | null;
  pass_direction_source?: string | null; rush_direction_source?: string | null;
  pass_depth_source?: string | null;
  render_context_version?: number; render_provider_version?: string;
  identity_context_version?: number;
  attribution_conflicts_json?: string | null;
  pass?: boolean; rush?: boolean; no_play?: boolean; complete?: boolean;
  interception?: boolean; turnover?: boolean; touchdown?: boolean;
  formation?: string | null; formation_source?: string | null;
  personnel_context?: {status: string; source_url?: string; scope?: string; entries?: Array<Record<string, unknown>>};
  id: string; text?: string | null; quarter?: number | null; clock?: string | null; down?: number | null; distance?: number | null;
  team_id?: string | null; end_team_id?: string | null; yards_to_goal?: number | null; end_yards_to_goal?: number | null;
  home_score?: number | null; away_score?: number | null; yards_gained?: number | null; play_type?: string | null;
  epa?: number | null; wpa?: number | null; cpoe?: number | null; participants?: CFBParticipant[];
};
export type DatasetManifest = {
  resolution_version?: string | null; input_manifest_ids?: string[];
  provider_id?: string; processing_version?: string;
  availability?: 'available' | 'partial' | 'source_unavailable' | 'download_failed' | 'season_unverified';
  availability_message?: string | null;
  source_url?: string; package_version?: string; attribution?: string; license?: string;
  manifest_id: string; sport: string; competition?: string | null; partition_key?: string | null; dataset: string; season: number; row_count: number; sha256: string; acquired_at: string; columns: string[];
  coverage?: {completed_matches?: number; expected_matches?: number; recorded_matches?: number; fetched_intervals?: number; expected_intervals?: number; retained_previous_data?: number; source_unavailable?: number};
};
export type AnalysisWindow = { season: number; weeks: [number, number]; segment?: string; start_date?: string; end_date?: string };
export type TeamOption = { value: string; label: string; group?: string | null };
/** How a sport's large game-detail data downloads: one whole-league file per season, when an analysis needs it, or per team. */
export type DetailStrategy = 'season_file' | 'on_demand' | 'per_team';
export type DownloadSelection = {kind: 'league' | 'team' | 'conference' | 'division'; ready: boolean; label: string;
  team_ids?: string[]; conference_id?: string; division_id?: string};
export type DownloadCatalog = {teams: TeamOption[]; conferences: TeamOption[]; divisions: TeamOption[]; season: number};
export type PlayerOption = {
  discovery_source?: string | null;
  player_id: string;
  name: string;
  teams: string[];
  positions: string[];
  seasons: number[];
  seasons_by_domain?: Record<string, number[]>;
};
export type AnalysisSubject = { type: 'team' | 'player'; id: string; team_id?: string; display_name?: string };
export type MetricOption = {
  preparable_seasons?: number[];
  value: string; label: string; category: string; description: string; analysis_domain: string; available_seasons: number[]; subject_types?: string[];
};
/** What a metric means and how it is calculated, shown from a metric's About button. */
export type MetricExplanation = {
  label: string; description: string; interpretation: string; qualifying_plays: string; formula: string; higher_is_better: boolean | null; limitations: string[];
};
export type SplitDimensionOption = {
  value: string; label: string; description: string; available_seasons: number[];
};
export type ComparisonWindowOption = { value: string; label: string; description: string };
export type AnalysisOptions = {
  automatic_preparation?: boolean; preparable_seasons?: number[];
  data_setup?: { required_datasets: string[]; recommended_datasets: string[]; descriptions: Record<string, string>; label: string; description: string;
    league_datasets?: string[]; detail_datasets?: string[]; detail_strategy?: DetailStrategy };
  sport: string;
  teams: TeamOption[];
  available_seasons: number[];
  syncable_seasons: number[];
  metrics: MetricOption[];
  default_metrics: string[];
  analysis_domains: Array<{ value: string; label: string; description: string; subject_type?: string }>;
  default_metrics_by_domain: Record<string, string[]>;
  split_dimensions: SplitDimensionOption[];
  comparison_windows: ComparisonWindowOption[];
  week_values: number[];
  syncable_datasets: string[];
  dataset_min_seasons: Record<string, number | null>;
  dataset_available_seasons?: Record<string, number[]>;
  subject_types?: Array<{value: 'team' | 'player'; label: string}>;
  season_segments?: Array<{value: string; label: string; description: string}>;
  segment_availability?: Record<string, string[]>;
  optional_capabilities?: Record<string, boolean>;
  current_season?: number | null;
};
export type InvestigationRequest = {
  sport: string;
  subject: AnalysisSubject;
  comparison_subject?: AnalysisSubject;
  question: string;
  analysis_domain: string;
  scope: { team: string; competition?: string; baseline: AnalysisWindow; comparison: AnalysisWindow; season_type: 'REG' | 'POST' | 'ALL'; comparison_design: string };
  metrics: string[];
  splits: string[];
};
export type Evidence = {
  unit?: string;
  evidence_id: string; metric?: string; label?: string; value?: number; baseline_value?: number;
  comparison_value?: number; sample_size?: number; caveats?: string[]; game_id?: string;
  play_id?: number; season?: number; team?: string; description?: string; epa?: number; metric_value?: number; supporting?: boolean;
  window?: 'baseline' | 'comparison'; evidence_role?: 'typical' | 'metric_example' | 'supports_change' | 'counterexample';
  selection_reason?: string; selection_metric?: string; candidate_pool_size?: number; selector_version?: string;
  context?: Record<string, string | number | boolean | null | string[]>;
  visualization?: PlayVisualization;
};
export type NBABoxScoreTeam = {
  team: string; name?: string | null; home_away?: string | null; points?: number | null;
  field_goals_made?: number | null; field_goals_attempted?: number | null;
  three_point_field_goals_made?: number | null; three_point_field_goals_attempted?: number | null;
  free_throws_made?: number | null; free_throws_attempted?: number | null; offensive_rebounds?: number | null;
  defensive_rebounds?: number | null; rebounds?: number | null; assists?: number | null; steals?: number | null;
  blocks?: number | null; turnovers?: number | null; fouls?: number | null;
};
export type NBABoxScorePlayer = {
  team: string; player_id?: string | null; name: string; position?: string | null; starter?: boolean | null;
  minutes?: number | null; points?: number | null; rebounds?: number | null; assists?: number | null; steals?: number | null;
  blocks?: number | null; turnovers?: number | null; plus_minus?: number | null;
};
/** College game setting from the ESPN schedule; ranks are AP ranks (1-25), missing when unranked. */
export type BasketballGameContext = {
  venue?: string | null; city?: string | null; neutral_site?: boolean | null; conference_game?: boolean | null;
  event?: string | null; home_rank?: number | null; away_rank?: number | null; attendance?: number | null;
};
export type NBABoxScore = {teams: NBABoxScoreTeam[]; players: NBABoxScorePlayer[]; source_packages?: string[]; note?: string;
  context?: BasketballGameContext};
export type NBAGamePlays = {plays: Evidence[]; box_score?: NBABoxScore | null; coverage: string; message?: string; retryable?: boolean};
/** A player who may fill an unrecorded NFL lineup slot; never confirmed on the field for the play. */
export type LineupCandidate = {name: string; position: string; status: 'projected' | 'played'; snap_share?: number | null};

export type PlayVisualization = {
  cfb_statistics?: {selected_play?: CFBRecordedPlay; rows?: Array<Record<string, string | number | null>>; schools?: Record<string, string>;
    covered_team_epa?: Array<{team_id: string; team_name?: string | null; epa_per_play: number; plays: number; games: number}>};
  cfb_scoring_events?: Array<{text?: string; quarter?: number; clock?: string; team_id?: string}>;
  sport?: string;
  source_packages?: string[];
  week?: number; quarter?: number; clock?: string; down?: number; yards_to_go?: number; yardline_100?: number;
  possession_team?: string; defensive_team?: string; possession_score?: number; defensive_score?: number;
  possession_timeouts?: number; defensive_timeouts?: number; score_differential?: number; goal_to_go?: boolean; play_type?: string;
  special_teams?: SpecialTeamsContext | null;
  formation?: string; personnel?: string; defensive_personnel?: string; shotgun?: boolean; no_huddle?: boolean; pass_length?: string;
  pass_location?: string; run_location?: string; run_gap?: string; air_yards?: number; yards_after_catch?: number;
  suppress_inferred_yac?: boolean;
  yards_gained?: number; passer?: string; receiver?: string; rusher?: string; touchdown?: boolean; turnover?: boolean;
  complete_pass?: boolean; interception?: boolean; fumble?: boolean; fumble_lost?: boolean; return_yards?: number;
  return_team?: string; turnover_player?: string; recovery_player?: string; recovery_team?: string; recovery_yards?: number;
  defensive_playmakers?: Array<{role: string; players: string[]}>;
  sack?: boolean; penalty?: boolean; first_down?: boolean; win_probability?: number; win_probability_added?: number;
  defenders_in_box?: number; pass_rushers?: number; route?: string; coverage_type?: string; man_zone?: string;
  pressure?: boolean; time_to_throw?: number; motion?: boolean; play_action?: boolean; rpo?: boolean; screen?: boolean;
  catchable_ball?: boolean; receiver_drop?: boolean; starting_hash?: string; qb_location?: string;
  offense_backfield_count?: number; defense_box_count?: number; blitzers?: number; trick_play?: boolean;
  qb_out_of_pocket?: boolean; interception_worthy?: boolean; throw_away?: boolean; read_thrown?: string;
  contested_ball?: boolean; created_reception?: boolean; qb_sneak?: boolean; qb_fault_sack?: boolean;
  offense_names?: string[]; offense_positions?: string[]; defense_names?: string[]; defense_positions?: string[];
  offense_identity_status?: Array<'recorded' | 'projected' | 'played'>; defense_identity_status?: Array<'recorded' | 'projected' | 'played'>;
  offense_lineup_candidates?: LineupCandidate[]; defense_lineup_candidates?: LineupCandidate[]; lineup_basis?: string;
  period?: number; event_type?: string; action_type?: string; player_id?: string; player_name?: string; team_id?: string;
  team_abbreviation?: string; home_team_abbreviation?: string; away_team_abbreviation?: string; home_score?: number; away_score?: number;
  scoring_play?: boolean; shooting_play?: boolean; shot_result?: string; shot_value?: number; shot_distance?: number;
  shot_x?: number; shot_y?: number; shot_coordinate_system?: string; possession_number?: number; offense_player_ids?: string[]; defense_player_ids?: string[];
  game_date?: string; home_team_name?: string; away_team_name?: string;
  soccer_timeline?: Array<{clock: string; text: string; type: string; sequence?: string; side?: 'home' | 'away' | 'neutral';
    spatial_context?: Record<string, unknown>; spatial_provider?: string; spatial_event_id?: string; spatial_match_method?: string;
    scoring_play?: boolean; player_in?: string; player_out?: string; id?: string; provider?: string;
    team_id?: string; athlete_id?: string; athlete_name?: string; period?: number | null; shirt_number?: string | number | null; position?: string | null;
    field_position_x?: number | null; field_position_y?: number | null; coordinate_system?: string}>;
  soccer_analytics?: Array<Record<string, unknown>>;
  soccer_analytics_manifest_ids?: string[];
  soccer_actions?: Array<Record<string, unknown>>;
  soccer_actions_count?: number;
  competition_stage?: string | null; match_status_detail?: string | null; match_notes?: string | null;
  home_shootout_score?: number | null; away_shootout_score?: number | null;
  home_expected_goals?: number | null; away_expected_goals?: number | null;
  quarter_seconds_remaining?: number; game_seconds_remaining?: number;
  secondary_player_name?: string; secondary_player_role?: string; tertiary_player_name?: string; tertiary_player_role?: string;
  /** College basketball state after the event: team fouls this half, the free-throw state each team shoots in, player fouls. */
  home_team_fouls?: number | null; away_team_fouls?: number | null; home_bonus?: string | null; away_bonus?: string | null;
  player_fouls?: number | null; player_fouled_out?: boolean | null; home_team_code?: string | null; away_team_code?: string | null;
};
export type Claim = { claim_id: string; claim_type: 'measured' | 'interpretation'; statement: string; evidence_ids: string[]; confidence: string };
export type Chart = { chart_id: string; title: string; specification: Record<string, unknown>; evidence_ids: string[] };
export type Investigation = {
  dataset_manifests?: DatasetManifest[];
  executions?: Array<{tool: string; version?: string; duration_ms?: number; parameters?: Record<string, unknown>; dataset_manifest_ids?: string[]; sql?: string | null}>;
  run: { investigation_id: string; parent_investigation_id?: string; sport?: string; subject?: AnalysisSubject; comparison_subject?: AnalysisSubject; question: string; analysis_domain?: string; metrics?: string[]; splits?: string[]; scope: { team: string; competition?: string; baseline: AnalysisWindow; comparison: AnalysisWindow; season_type: string; comparison_design?: string }; created_at: string };
  summary: string; claims: Claim[]; aggregate_evidence: Evidence[]; play_evidence: Evidence[];
  charts: Chart[]; methodological_caveats: string[]; model_id?: string; fallback_used: boolean;
};
export type InvestigationSummary = Pick<Investigation, 'run' | 'summary' | 'model_id' | 'fallback_used'>;
export type Capabilities = { providers: string[]; configured_provider: string; model_configured: boolean; custom_analysis: boolean; sports: string[]; job_progress_transport?: 'stream' | 'poll' };
export type ModelProviderId = 'azure_foundry' | 'ollama';
export type ModelSettings = {
  provider: string; provider_label: string; configured: boolean;
  model: string; chat_model: string; reasoning_effort: string; chat_reasoning_effort: string;
  foundry_endpoint: string; foundry_api_key_set: boolean; foundry_authentication: 'api_key' | 'azure_identity';
  ollama_base_url: string; ollama_model: string;
  planner_model: string; planner_reasoning_effort: string; synthesis_model: string; synthesis_reasoning_effort: string;
  review_model: string; review_reasoning_effort: string;
  model_timeout_seconds: number; model_max_retries: number; ollama_num_ctx: number;
  status: { state: 'idle' | 'connecting' | 'ready'; message: string | null; model_id: string | null };
  providers: Array<{ id: ModelProviderId; label: string }>; reasoning_efforts: string[];
  editable: boolean; read_only_reason: string | null; persistence: 'saved' | 'session'; persistence_detail: string;
};
export type ModelSettingsUpdate = {
  provider: ModelProviderId; model?: string; chat_model?: string; reasoning_effort?: string; chat_reasoning_effort?: string;
  foundry_endpoint?: string; foundry_api_key?: string; clear_api_key?: boolean; ollama_base_url?: string; ollama_model?: string;
  planner_model?: string; planner_reasoning_effort?: string; synthesis_model?: string; synthesis_reasoning_effort?: string;
  review_model?: string; review_reasoning_effort?: string;
  model_timeout_seconds?: number; model_max_retries?: number; ollama_num_ctx?: number;
};
export type ModelSettingsResult = { ok: boolean; error: string | null; field?: string | null; warning?: string | null; settings: ModelSettings };
export type SportOption = { value: string; label: string; available: boolean; live_available: boolean; live_message?: string };
