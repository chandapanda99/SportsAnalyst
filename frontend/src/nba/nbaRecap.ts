import type {Evidence} from '../types';

/** Regulation quarters are 12 minutes; each overtime is 5. */
export const QUARTER_SECONDS = 720;
export const OVERTIME_SECONDS = 300;

export type MarginPoint = {playId: number; elapsed: number; period: number; clock: string; margin: number; home: number; away: number};
export type RecapShot = {
  playId: number; period: number; clock: string; team: string; player: string; description: string;
  made: boolean; x: number | null; y: number | null; value: number | null; distance: number | null;
};

export function periodStart(period: number) {
  return period <= 4 ? (period - 1) * QUARTER_SECONDS : 4 * QUARTER_SECONDS + (period - 5) * OVERTIME_SECONDS;
}

export function periodLength(period: number) {
  return period <= 4 ? QUARTER_SECONDS : OVERTIME_SECONDS;
}

export function periodLabel(period: number) {
  return period <= 4 ? `Q${period}` : period === 5 ? 'OT' : `${period - 4}OT`;
}

/** Seconds remaining in the period from the recorded value, else from the recorded display clock. */
export function clockSeconds(play: Evidence): number | null {
  const visualization = play.visualization;
  const recorded = visualization?.quarter_seconds_remaining;
  if (recorded != null && Number.isFinite(recorded)) return recorded;
  const clock = visualization?.clock?.trim();
  if (!clock) return null;
  const minutes = clock.match(/^(\d{1,2}):(\d{2}(?:\.\d+)?)$/);
  if (minutes) return Number(minutes[1]) * 60 + Number(minutes[2]);
  const seconds = clock.match(/^(\d{1,2}(?:\.\d+)?)$/);
  return seconds ? Number(seconds[1]) : null;
}

/** Game seconds elapsed when the event was recorded; null when the period or clock is missing. */
export function elapsedSeconds(play: Evidence): number | null {
  const period = play.visualization?.period ?? play.visualization?.quarter;
  const remaining = clockSeconds(play);
  if (!period || remaining == null) return null;
  const length = periodLength(period);
  return periodStart(period) + Math.max(0, Math.min(length, length - remaining));
}

/** Recorded score margin (home minus away) after each event with a recorded score and time. Nothing is interpolated. */
export function marginTimeline(plays: Evidence[]): MarginPoint[] {
  const points: MarginPoint[] = [];
  for (const play of plays) {
    const visualization = play.visualization;
    const home = visualization?.home_score;
    const away = visualization?.away_score;
    const elapsed = elapsedSeconds(play);
    if (home == null || away == null || elapsed == null || play.play_id == null) continue;
    points.push({playId: play.play_id, elapsed, period: visualization?.period ?? 0, clock: visualization?.clock ?? '',
      margin: home - away, home, away});
  }
  return points;
}

/** Points where the recorded leader switched teams; ties do not end a lead until the other team goes ahead. */
export function leadChanges(points: MarginPoint[]) {
  const changes: MarginPoint[] = [];
  let leader = 0;
  for (const point of points) {
    const sign = Math.sign(point.margin);
    if (sign === 0) continue;
    if (leader !== 0 && sign !== leader) changes.push(point);
    leader = sign;
  }
  return changes;
}

export function isTimeout(play: Evidence) {
  return /timeout/i.test(`${play.visualization?.event_type ?? ''} ${play.description ?? ''}`);
}

export function timeouts(plays: Evidence[]) {
  return plays.flatMap(play => {
    const elapsed = elapsedSeconds(play);
    return isTimeout(play) && elapsed != null ? [{playId: play.play_id ?? 0, elapsed, team: play.visualization?.team_abbreviation ?? play.team ?? '',
      description: play.description ?? 'Timeout'}] : [];
  });
}

function isFreeThrow(play: Evidence) {
  return /free throw/i.test(`${play.visualization?.event_type ?? ''} ${play.description ?? ''}`);
}

/** Field-goal attempts only; a coordinate is used only when it was recorded on the half court. */
export function gameShots(plays: Evidence[]): RecapShot[] {
  return plays.flatMap(play => {
    const visualization = play.visualization;
    const result = visualization?.shot_result?.toLowerCase();
    if (!visualization || isFreeThrow(play) || !(visualization.shooting_play || result === 'made' || result === 'missed')) return [];
    if (result !== 'made' && result !== 'missed') return [];
    const recorded = visualization.shot_coordinate_system === 'court_feet' && visualization.shot_x != null && visualization.shot_y != null
      && visualization.shot_x >= 0 && visualization.shot_x <= 50 && visualization.shot_y >= 0 && visualization.shot_y <= 47;
    return [{
      playId: play.play_id ?? 0, period: visualization.period ?? 0, clock: visualization.clock ?? '',
      team: visualization.team_abbreviation ?? play.team ?? '', player: visualization.player_name ?? 'Player not recorded',
      description: play.description ?? '', made: result === 'made',
      x: recorded ? visualization.shot_x! : null, y: recorded ? visualization.shot_y! : null,
      value: visualization.shot_value ?? null, distance: visualization.shot_distance ?? null,
    }];
  });
}
