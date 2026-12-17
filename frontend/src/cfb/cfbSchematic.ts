import type {CFBAttributionConflict, CFBGameRosterPlayer, CFBRecordedPlay, CFBTeamContext, PlayVisualization} from '../types';
import {buildPlaySchematic} from '../football/playSchematic';
import {resolveSpecialTeams} from '../football/specialTeamsSchematic';

/** ESPN sends camelCase roles (passDefender, sackedBy, assistedBy, forcedBy); compare them as snake_case. */
const normalizeRole = (role: string) => role.trim().replace(/([a-z0-9])([A-Z])/g, '$1_$2').toLowerCase().replace(/[ -]+/g, '_');
const rolePositions: Record<string, string> = {passer: 'QB', receiver: 'WR', rusher: 'RB',
  tackler: 'LB', assisted_by: 'LB', tackle_assist: 'LB', sacker: 'DE', sacked_by: 'DE', sack_assist: 'DE',
  interceptor: 'DB', interception: 'DB', pass_defender: 'DB', forced_by: 'DB'};
const defensiveRoles = new Set(['tackler', 'assisted_by', 'tackle_assist', 'sacker', 'sacked_by', 'sack_assist',
  'interceptor', 'interception', 'pass_defender', 'forced_by']);
function positionGroup(position: string) {
  const value = position.toUpperCase();
  if (['LT', 'LG', 'C', 'RG', 'RT', 'OT', 'OG', 'OL', 'G', 'T'].includes(value)) return 'OL';
  if (['RB', 'HB', 'FB'].includes(value)) return 'RB';
  if (['DT', 'NT', 'DE', 'DL', 'EDGE'].includes(value)) return 'DL';
  if (['LB', 'ILB', 'OLB', 'MLB'].includes(value)) return 'LB';
  if (['CB', 'DB', 'NB', 'S', 'FS', 'SS'].includes(value)) return 'DB';
  return value;
}

/**
 * Fill unrecorded template slots for presentation only: flagged game starters first, then players with a
 * game box-score line, most involved first. Neither is confirmed on the field for this snap.
 */
function projectLineup(visualization: PlayVisualization, event: CFBRecordedPlay, teams: CFBTeamContext[], roster: CFBGameRosterPlayer[]) {
  const template = buildPlaySchematic(visualization, 20);
  const recordedIds = new Set((event.participants ?? []).map(actor => actor.athlete_id));
  const used = new Set(recordedIds);
  let projectedCount = 0;
  let playedCount = 0;
  for (const side of ['offense', 'defense'] as const) {
    const team = side === 'offense' ? event.team_id : teams.find(team => team.id !== event.team_id)?.id;
    if (!team) continue;
    const names = visualization[`${side}_names`]!;
    const positions = visualization[`${side}_positions`]!;
    const status: Array<'recorded' | 'projected' | 'played'> = names.map(() => 'recorded');
    const slots = template.players.filter(player => player.side === side && !player.recorded);
    const eligible = (player: CFBGameRosterPlayer) => player.team_id === team && !player.did_not_play
      && Boolean(player.name && player.position) && !used.has(player.athlete_id);
    const candidates = roster.filter(player => player.starter && eligible(player));
    const played = roster.filter(player => player.played_in_game && !player.starter && eligible(player))
      .sort((left, right) => (right.box_score_activity ?? 0) - (left.box_score_activity ?? 0));
    for (const slot of slots) {
      const group = positionGroup(slot.position);
      const matches = candidates.filter(player => !used.has(player.athlete_id) && positionGroup(player.position!) === group);
      const remainingSlots = slots.filter(player => positionGroup(player.position) === group).length;
      // Ambiguous starter lists must not crowd out a confirmed substitute.
      if (matches.length && candidates.filter(player => positionGroup(player.position!) === group).length <= remainingSlots) {
        const candidate = matches.find(player => player.position === slot.position) ?? matches[0];
        names.push(candidate.name!); positions.push(candidate.position!); status.push('projected');
        used.add(candidate.athlete_id); projectedCount += 1;
        continue;
      }
      const participant = played.find(player => !used.has(player.athlete_id) && positionGroup(player.position!) === group);
      if (!participant) continue;
      names.push(participant.name!); positions.push(participant.position!); status.push('played');
      used.add(participant.athlete_id); playedCount += 1;
    }
    visualization[`${side}_identity_status`] = status;
  }
  return {projectedCount, playedCount};
}

/** Credits ESPN's play record gives an athlete the game box score contradicts (e.g. an offensive player as interceptor). */
export function collegeAttributionConflicts(event: CFBRecordedPlay): CFBAttributionConflict[] {
  try {
    const parsed = JSON.parse(event.attribution_conflicts_json || '[]');
    return Array.isArray(parsed) ? parsed.filter(item => item && typeof item === 'object' && item.recorded_athlete_id) : [];
  } catch { return []; }
}

const creditedRoles: Record<string, string> = {sacked_by: 'Sack', forced_by: 'Forced fumble', recoverer: 'Fumble recovery',
  pass_defender: 'Pass breakup', tackler: 'Tackle', assisted_by: 'Tackle'};
const playmakerOrder = ['Interception', 'Sack', 'Forced fumble', 'Fumble recovery', 'Pass breakup', 'Tackle'];

/**
 * Defenders ESPN credits on a recorded play, most decisive first, e.g. "Sack: A. Smith · Tackle: B. Jones".
 * Only the team without the ball is credited (a blank school counts unless the athlete also has an offensive
 * role); an interception is logged as a pass defense, and a tackler already named for a bigger play is not repeated.
 */
export function collegePlaymakers(event: CFBRecordedPlay) {
  const participants = event.participants ?? [];
  const context = collegeProviderContext(event);
  const offensive = new Set(participants.filter(actor => ['passer', 'rusher', 'receiver', 'fumbler'].includes(normalizeRole(actor.role)))
    .map(actor => actor.athlete_id));
  const intercepted = Boolean(event.interception || context.int);
  const fumble = Boolean(context.fumble_vec) || participants.some(actor => normalizeRole(actor.role) === 'fumbler');
  const credits = new Map<string, {name: string; roles: Set<string>}>();
  for (const actor of participants) {
    const role = normalizeRole(actor.role);
    const base = creditedRoles[role];
    if (!base || !actor.athlete_id || !actor.name) continue;
    if (actor.team_id ? actor.team_id === event.team_id : offensive.has(actor.athlete_id)) continue;
    if (role === 'recoverer' && !fumble) continue;
    const entry = credits.get(actor.athlete_id) ?? {name: actor.name, roles: new Set<string>()};
    entry.roles.add(role === 'pass_defender' && intercepted ? 'Interception' : base);
    credits.set(actor.athlete_id, entry);
  }
  // When ESPN logged an offensive player as the interceptor, the game box score's credit is used instead.
  for (const conflict of collegeAttributionConflicts(event)) {
    if (conflict.role !== 'Interception' || !conflict.box_score_athlete_id || !conflict.box_score_name) continue;
    const entry = credits.get(conflict.box_score_athlete_id) ?? {name: conflict.box_score_name, roles: new Set<string>()};
    entry.roles.add('Interception');
    credits.set(conflict.box_score_athlete_id, entry);
  }
  // Scoring-summary plays carry the interceptor only in the parsed text; used when no pass defender was logged at all.
  const textInterceptor = typeof context.interception_player_name === 'string' ? context.interception_player_name : '';
  const offenseNames = new Set(participants.filter(actor => offensive.has(actor.athlete_id)).map(actor => actor.name));
  if (intercepted && textInterceptor && !offenseNames.has(textInterceptor)
      && !participants.some(actor => normalizeRole(actor.role) === 'pass_defender')) {
    credits.set(`text:${textInterceptor}`, {name: textInterceptor, roles: new Set(['Interception'])});
  }
  const named = new Set<string>();
  const lines: string[] = [];
  for (const role of playmakerOrder) {
    const players = [...credits].filter(([id, entry]) => entry.roles.has(role) && !(role === 'Tackle' && named.has(id)))
      .map(([, entry]) => entry.name);
    for (const [id, entry] of credits) if (entry.roles.has(role)) named.add(id);
    if (players.length) lines.push(`${role}: ${players.join(', ')}`);
  }
  return lines;
}

export function collegeProviderContext(event: CFBRecordedPlay): Record<string, string | number | boolean> {
  try {
    const data = JSON.parse(event.provider_context_json || '{}');
    if (!data || typeof data !== 'object' || Array.isArray(data)) return {};
    const result: Record<string, string | number | boolean> = {};
    for (const [key, value] of Object.entries(data)) {
      if (typeof value === 'string' || typeof value === 'boolean' || (typeof value === 'number' && Number.isFinite(value))) result[key] = value;
    }
    return result;
  } catch { return {}; }
}

/** Adapt recorded college inputs without promoting template choices to measured facts. */
export function adaptCollegePlay(event: CFBRecordedPlay, teams: CFBTeamContext[], roster: CFBGameRosterPlayer[] = [], showProjected = false) {
  const text = event.text ?? '';
  const kind = (event.play_type ?? '').toLowerCase();
  const provider = collegeProviderContext(event);
  const noPlay = event.no_play === true || provider.penalty_negated_play === true
    || provider.penalty_enforcement === 'no_play' || kind === 'penalty' || /\bno play\b|play nullified/i.test(text);
  const isPass = event.pass === true || /pass|sack|intercept/i.test(kind)
    || (event.participants ?? []).some(actor => ['passer', 'receiver'].includes(actor.role.toLowerCase()));
  const isRush = event.rush === true || /rush|\brun\b/i.test(kind)
    || (event.participants ?? []).some(actor => actor.role.toLowerCase() === 'rusher');
  const validPosition = event.yards_to_goal != null && event.yards_to_goal >= 0 && event.yards_to_goal <= 100;
  const specialTeams = /kickoff|punt|field goal|extra point|conversion|two.point/i.test(kind);
  const reconstruct = validPosition && !noPlay && !specialTeams && (isPass || isRush);
  const offense = teams.find(team => team.id === event.team_id);
  const defense = offense ? teams.find(team => team.id !== offense.id) : undefined;
  const offenseNames: string[] = [], offensePositions: string[] = [];
  const defenseNames: string[] = [], defensePositions: string[] = [];
  const seen = new Set<string>();
  const actors: Record<string, string> = {};
  // Combine roles before assigning a slot: a scorer/penalty entry must not mask
  // the same athlete's more informative passer, sack or tackle role.
  const participants = [...(event.participants ?? [])].sort((a, b) =>
    Number(Boolean(rolePositions[normalizeRole(b.role)])) - Number(Boolean(rolePositions[normalizeRole(a.role)])));
  for (const actor of participants) {
    const role = normalizeRole(actor.role);
    const name = actor.name || `ESPN athlete ${actor.athlete_id}`;
    const offensiveRole = ['passer', 'receiver', 'rusher'].includes(role);
    const defensiveRole = defensiveRoles.has(role);
    actors[role] ??= name;
    if (seen.has(actor.athlete_id)) continue;
    const side = actor.team_id && offense && defense
      ? actor.team_id === offense.id ? 'offense' : actor.team_id === defense.id ? 'defense' : null
      : offensiveRole ? 'offense' : defensiveRole ? 'defense' : null;
    if (!side) continue;
    seen.add(actor.athlete_id);
    // Role-derived slots are schematic positions, not verified roster positions.
    const position = actor.position?.toUpperCase() || rolePositions[role] || 'UNK';
    (side === 'offense' ? offenseNames : defenseNames).push(name);
    (side === 'offense' ? offensePositions : defensePositions).push(position);
  }
  const gain = event.yards_gained ?? (validPosition && event.end_yards_to_goal != null && event.end_team_id === event.team_id
    ? event.yards_to_goal! - event.end_yards_to_goal : undefined);
  const visualization: PlayVisualization = {
    sport: 'cfb', yardline_100: validPosition ? event.yards_to_goal! : undefined,
    yards_to_go: event.distance ?? undefined, down: event.down ?? undefined,
    quarter: event.quarter ?? undefined, clock: event.clock ?? undefined,
    formation: event.formation ?? undefined, shotgun: /shotgun/i.test(event.formation ?? ''),
    play_type: specialTeams ? event.play_type ?? undefined : isPass ? 'pass' : isRush ? 'run' : undefined,
    yards_gained: gain, passer: actors.passer, receiver: actors.receiver, rusher: actors.rusher,
    air_yards: event.air_yards ?? undefined, yards_after_catch: event.yards_after_catch ?? undefined,
    suppress_inferred_yac: event.yards_after_catch == null,
    pass_location: event.pass_direction ?? undefined, run_location: event.rush_direction ?? undefined,
    pass_length: event.pass_depth ?? undefined,
    sack: /sack/i.test(kind), interception: event.interception ?? /intercept/i.test(kind),
    complete_pass: event.complete ?? (/pass reception|pass completion|passing touchdown/i.test(kind)
      || (/\bcomplete(?:d)? to\b/i.test(text) && !/\bincomplete\b|intercept/i.test(text))),
    touchdown: event.touchdown ?? /touchdown/i.test(kind),
    pressure: typeof provider.qb_hurry === 'boolean' ? provider.qb_hurry : undefined,
    fumble: typeof provider.fumble_vec === 'boolean' ? provider.fumble_vec : undefined,
    fumble_lost: typeof provider.fumble_lost === 'boolean' ? provider.fumble_lost : undefined,
    turnover_player: actors.interceptor,
    offense_names: offenseNames, offense_positions: offensePositions,
    defense_names: defenseNames, defense_positions: defensePositions,
    possession_team: offense?.abbreviation ?? offense?.name ?? 'Offense',
    defensive_team: defense?.abbreviation ?? defense?.name ?? 'Defense',
  };
  const kick = resolveSpecialTeams(visualization, text);
  if (kick) {
    const providerNumber = (field: string) => typeof provider[field] === 'number' && Number.isFinite(provider[field]) ? provider[field] as number : undefined;
    const kickDistance = providerNumber(kick.kind === 'punt' ? 'yds_punted' : kick.kind === 'kickoff' ? 'yds_kickoff' : 'yds_fg');
    const returnDistance = providerNumber(kick.kind === 'punt' ? 'yds_punt_return' : 'yds_kickoff_return');
    const kicker = participants.find(actor => /^(kicker|punter|kickoff_kicker)$/.test(normalizeRole(actor.role)));
    const returner = participants.find(actor => /^(returner|kick_returner|kickoff_returner|punt_returner)$/.test(normalizeRole(actor.role)));
    const kicking = teams.find(team => team.id === kicker?.team_id)
      ?? (returner?.team_id ? teams.find(team => team.id !== returner.team_id) : undefined) ?? offense;
    const receiving = kicking ? teams.find(team => team.id !== kicking.id) : defense;
    const end = event.end_yards_to_goal != null && event.end_team_id && kicking
      ? event.end_team_id === kicking.id ? event.end_yards_to_goal : event.end_team_id === receiving?.id ? 100 - event.end_yards_to_goal : undefined
      : undefined;
    const prefix = kick.kind === 'punt' ? 'punt' : 'kickoff';
    visualization.special_teams = {...kick, no_play: noPlay,
      kick_distance: kickDistance != null && (kickDistance > 0 || !['field_goal', 'extra_point'].includes(kick.kind)) ? kickDistance : kick.kick_distance,
      return_yards: returnDistance ?? kick.return_yards,
      blocked: kick.blocked || provider.punt_blocked === true,
      touchback: kick.touchback || provider[`${prefix}_tb`] === true,
      fair_catch: kick.fair_catch || provider[`${prefix}_fair_catch`] === true,
      downed: kick.downed || provider[`${prefix}_downed`] === true,
      out_of_bounds: kick.out_of_bounds || provider[`${prefix}_oob`] === true,
      onside: kick.onside || provider.kickoff_onside === true,
      kicking_team: kicking?.abbreviation ?? kicking?.name, receiving_team: receiving?.abbreviation ?? receiving?.name,
      kicker: kicker?.name, returner: returner?.name,
      start_yards_to_goal: validPosition && kicking ? kicking.id === event.team_id ? event.yards_to_goal : 100 - event.yards_to_goal! : undefined,
      end_yards_to_goal: !/penalty/i.test(text) ? end ?? kick.end_yards_to_goal : undefined,
      return_touchdown: event.touchdown && Boolean(returner), source: kickDistance != null || returnDistance != null
        ? 'Recorded ESPN actors and SportsDataverse text-derived kick/return distances' : 'Recorded ESPN play context and explicitly stated narrative distances'};
  }
  const airYardsAvailable = event.air_yards != null && Number.isFinite(event.air_yards);
  const yardsAfterCatchAvailable = event.yards_after_catch != null && Number.isFinite(event.yards_after_catch);
  const returnYards = typeof provider.yds_int_return === 'number' && provider.yds_int_return >= 0 ? provider.yds_int_return : undefined;
  const verifiedInterceptionPath = visualization.interception && airYardsAvailable && returnYards != null;
  if (verifiedInterceptionPath) visualization.return_yards = returnYards;
  const movement = reconstruct && (gain != null || airYardsAvailable) && !visualization.fumble_lost
    && (verifiedInterceptionPath || (!visualization.interception && !event.turnover));
  const {projectedCount, playedCount} = reconstruct && showProjected
    ? projectLineup(visualization, event, teams, roster) : {projectedCount: 0, playedCount: 0};
  return {visualization, reconstruct, movement, projectedCount, playedCount,
    inference: {lineup: reconstruct, alignment: reconstruct, box: reconstruct, rushAssignments: reconstruct,
      trajectory: movement, airYardsAvailable, yardsAfterCatchAvailable},
    note: noPlay ? 'Nullified or penalty-only play: no live-play trajectory or lineup is reconstructed.'
      : !validPosition ? 'Starting field position is unavailable: no lineup or trajectory is reconstructed.'
        : !reconstruct ? 'Special-teams or unclassified play: no scrimmage formation is assumed.'
          : 'Illustrative reconstruction: unrecorded players use generic formation slots. Alignment, box and rush assignments are inferred, not tracking data. Role-based positions are schematic. '
            + (airYardsAvailable ? 'Pass distance uses provider-derived air yards from the recorded catch/target spot.' : 'Air yards are unavailable; movement uses net yards, not a measured catch location.')
            + (yardsAfterCatchAvailable ? ' After-catch distance uses provider-derived YAC.' : ' Yards after catch are unavailable.')
            + ' Lateral coordinates and curve shapes remain illustrative.'
            + (!movement ? ' No trajectory is shown because the endpoint or turnover path cannot be established.' : '')};
}
