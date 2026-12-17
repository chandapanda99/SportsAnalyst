import type {PlayVisualization} from '../types';
import {buildPlaySchematic} from '../football/playSchematic';

function positionGroup(position: string) {
  const value = position.toUpperCase();
  if (['LT', 'LG', 'C', 'RG', 'RT', 'OT', 'OG', 'OL', 'G', 'T'].includes(value)) return 'OL';
  if (['RB', 'HB', 'FB'].includes(value)) return 'RB';
  if (['DT', 'NT', 'DE', 'DL', 'EDGE'].includes(value)) return 'DL';
  if (['LB', 'ILB', 'OLB', 'MLB'].includes(value)) return 'LB';
  if (['CB', 'DB', 'NB', 'S', 'SAF', 'FS', 'SS'].includes(value)) return 'DB';
  return value;
}

/**
 * Fill the slots no participation record names, for presentation only: depth-chart starters as of kickoff first,
 * then players with snaps on that side in this game, most used first. Neither is confirmed on the field for the snap.
 */
export function projectNflLineup(visualization: PlayVisualization = {}) {
  const offenseCandidates = visualization.offense_lineup_candidates ?? [];
  const defenseCandidates = visualization.defense_lineup_candidates ?? [];
  if (visualization.special_teams || (!offenseCandidates.length && !defenseCandidates.length)) {
    return {visualization, projectedCount: 0, playedCount: 0};
  }
  const projected: PlayVisualization = {
    ...visualization,
    offense_names: [...visualization.offense_names ?? []], offense_positions: [...visualization.offense_positions ?? []],
    defense_names: [...visualization.defense_names ?? []], defense_positions: [...visualization.defense_positions ?? []],
  };
  const template = buildPlaySchematic(projected);
  let projectedCount = 0;
  let playedCount = 0;
  for (const side of ['offense', 'defense'] as const) {
    const candidates = side === 'offense' ? offenseCandidates : defenseCandidates;
    const names = projected[`${side}_names`]!;
    const positions = projected[`${side}_positions`]!;
    const status: Array<'recorded' | 'projected' | 'played'> = names.map(() => 'recorded');
    const used = new Set<number>();
    const pick = (slotPosition: string, kind: 'projected' | 'played') => {
      const group = positionGroup(slotPosition);
      const open = candidates.map((candidate, index) => ({candidate, index}))
        .filter(({candidate, index}) => !used.has(index) && candidate.status === kind && positionGroup(candidate.position) === group);
      return open.find(({candidate}) => candidate.position.toUpperCase() === slotPosition.toUpperCase()) ?? open[0];
    };
    for (const slot of template.players.filter(player => player.side === side && !player.recorded)) {
      const match = pick(slot.position, 'projected') ?? pick(slot.position, 'played');
      if (!match) continue;
      used.add(match.index);
      names.push(match.candidate.name);
      positions.push(match.candidate.position);
      status.push(match.candidate.status);
      if (match.candidate.status === 'projected') projectedCount += 1; else playedCount += 1;
    }
    projected[`${side}_identity_status`] = status;
  }
  return {visualization: projected, projectedCount, playedCount};
}
