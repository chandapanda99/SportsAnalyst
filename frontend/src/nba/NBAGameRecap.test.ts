import {cleanup, fireEvent, render, screen} from '@testing-library/svelte';
import {afterEach, describe, expect, it, vi} from 'vitest';
import NBAGameRecap from './NBAGameRecap.svelte';
import {elapsedSeconds, foulMoments, gameShots, leadChanges, marginTimeline, timeouts} from './nbaRecap';
import type {Evidence} from '../types';

afterEach(() => {cleanup(); vi.useRealTimers();});

function event(play_id: number, period: number, clock: string, home: number | undefined, away: number | undefined,
  extra: Partial<NonNullable<Evidence['visualization']>> = {}, description = 'Recorded event'): Evidence {
  return {evidence_id: `event-${play_id}`, season: 2025, game_id: '401', play_id, description,
    visualization: {sport: 'nba', period, clock, home_score: home, away_score: away, home_team_abbreviation: 'BOS',
      away_team_abbreviation: 'LAL', ...extra}};
}

const plays: Evidence[] = [
  event(1, 1, '11:42', 3, 0, {shooting_play: true, shot_result: 'Made', team_abbreviation: 'BOS', player_name: 'Jayson Tatum',
    shot_x: 8, shot_y: 23, shot_coordinate_system: 'court_feet', shot_value: 3, shot_distance: 26}, 'Tatum makes three'),
  event(2, 1, '10:00', 3, 3, {shooting_play: true, shot_result: 'Made', team_abbreviation: 'LAL', player_name: 'LeBron James',
    shot_x: 25, shot_y: 6, shot_coordinate_system: 'court_feet'}, 'James makes layup'),
  event(3, 2, '8:00', 3, 5, {shooting_play: true, shot_result: 'Made', team_abbreviation: 'LAL', player_name: 'LeBron James'},
    'James makes jumper'),
  event(4, 2, '7:40', 3, 5, {event_type: 'Full Timeout', team_abbreviation: 'BOS'}, 'Celtics Full timeout'),
  event(5, 3, '5:12', 8, 5, {shooting_play: true, shot_result: 'Missed', team_abbreviation: 'BOS', player_name: 'Jaylen Brown',
    shot_x: 40, shot_y: 18, shot_coordinate_system: 'court_feet'}, 'Brown misses jumper'),
  event(6, 3, '5:00', 8, 5, {shooting_play: true, shot_result: 'Made', event_type: 'Free Throw - 1 of 2', team_abbreviation: 'BOS'},
    'Brown makes free throw 1 of 2'),
  event(7, 4, '', undefined, undefined, {shooting_play: true, shot_result: 'Missed', team_abbreviation: 'LAL', player_name: 'Austin Reaves',
    shot_x: 70, shot_y: 10, shot_coordinate_system: 'court_feet'}, 'Reaves misses three'),
];

describe('NBA recap helpers', () => {
  it('measures elapsed time, lead changes and timeouts from recorded fields only', () => {
    expect(elapsedSeconds(plays[0])).toBe(18);
    expect(elapsedSeconds(event(9, 5, '4:00', 1, 1))).toBe(2940);
    expect(elapsedSeconds(plays[6])).toBeNull();
    const points = marginTimeline(plays);
    expect(points.map(point => point.playId)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(leadChanges(points).map(point => point.playId)).toEqual([3, 5]);
    expect(timeouts(plays).map(item => item.playId)).toEqual([4]);
  });

  it('keeps field-goal attempts, excludes free throws and never invents coordinates', () => {
    const shots = gameShots(plays);
    expect(shots.map(shot => shot.playId)).toEqual([1, 2, 3, 5, 7]);
    expect(shots.find(shot => shot.playId === 3)?.x).toBeNull();
    // Off the half court: treated as unrecorded rather than clamped.
    expect(shots.find(shot => shot.playId === 7)?.x).toBeNull();
  });
});

describe('NBA game recap', () => {
  it('draws the margin timeline with lead changes, timeouts and the cited event', async () => {
    const onopen = vi.fn();
    const {container} = render(NBAGameRecap, {plays, citedId: 5, home: 'BOS', away: 'LAL', season: 2025, onopen});
    expect(screen.getByText(/2 lead changes/)).toBeTruthy();
    expect(screen.getByText(/1 recorded timeout/)).toBeTruthy();
    expect(container.querySelector('.cited')).toBeTruthy();
    expect(container.querySelectorAll('.timeout')).toHaveLength(1);
    await fireEvent.click(screen.getByRole('button', {name: /Lead change Q2 8:00: LAL \+2/}));
    expect(onopen).toHaveBeenCalledWith(3);
  });

  it('plots located shots, states missing coordinates, filters, steps and plays back', async () => {
    vi.useFakeTimers();
    const onopen = vi.fn();
    const {container} = render(NBAGameRecap, {plays, citedId: 5, home: 'BOS', away: 'LAL', onopen});
    expect(container.querySelectorAll('.court .shot')).toHaveLength(3);
    expect(screen.getByText(/3 of 5 field-goal attempts have recorded coordinates/)).toBeTruthy();
    expect(screen.getByText(/2 without recorded coordinates are not plotted/)).toBeTruthy();
    expect(container.querySelector('.shot-detail h6')?.textContent).toContain('Jayson Tatum');
    await fireEvent.click(container.querySelectorAll('.court .shot')[2]);
    expect(container.querySelector('.shot-detail h6')?.textContent).toContain('Jaylen Brown');
    expect(container.querySelector('.shot-detail')?.textContent).toContain('#5 · used in the report');
    await fireEvent.click(screen.getByRole('button', {name: 'Open event details'}));
    expect(onopen).toHaveBeenCalledWith(5);
    await fireEvent.click(screen.getByRole('button', {name: 'Previous shot'}));
    expect(container.querySelector('.shot-detail h6')?.textContent).toContain('LeBron James');
    await fireEvent.click(screen.getByRole('button', {name: 'Previous shot'}));
    await fireEvent.click(screen.getByRole('button', {name: 'Play shots'}));
    await vi.advanceTimersByTimeAsync(1500);
    expect(container.querySelector('.shot-detail h6')?.textContent).toContain('LeBron James');
    await vi.advanceTimersByTimeAsync(1500);
    expect(container.querySelector('.shot-detail h6')?.textContent).toContain('Jaylen Brown');
    expect(screen.getByRole('button', {name: 'Play shots'})).toBeTruthy();
    await fireEvent.change(screen.getByLabelText('Shot quarter'), {target: {value: '2'}});
    expect(container.querySelectorAll('.court .shot')).toHaveLength(0);
    expect(screen.getByText('No recorded shot locations match these filters.')).toBeTruthy();
    await fireEvent.change(screen.getByLabelText('Shot quarter'), {target: {value: 'all'}});
    await fireEvent.change(screen.getByLabelText('Shot player'), {target: {value: 'LeBron James'}});
    expect(container.querySelectorAll('.court .shot')).toHaveLength(1);
    expect(screen.getByText(/1 of 2 field-goal attempts/)).toBeTruthy();
  });
});

it('marks when a college team reaches the bonus and when a player fouls out', () => {
  const event = (play_id: number, clock: string, extra: Record<string, unknown>) => ({evidence_id: `e${play_id}`, play_id, season: 2026,
    visualization: {sport: 'mbb', period: 2, clock, home_team_abbreviation: '130', away_team_abbreviation: '41',
      home_team_code: 'MICH', away_team_code: 'CONN', ...extra}}) as unknown as Evidence;
  const moments = foulMoments([
    event(1, '10:00', {home_bonus: 'one_and_one'}), event(2, '9:00', {home_bonus: 'one_and_one'}),
    event(3, '1:07', {home_bonus: 'double_bonus', event_type: 'PersonalFoul', player_id: '9', player_name: 'A Guard',
      player_fouled_out: true, team_abbreviation: '41'}),
  ]);
  expect(moments.map(moment => moment.kind)).toEqual(['one_and_one', 'double_bonus', 'foul_out']);
  expect(moments[0].label).toBe('MICH in the 1-and-1 · H2 10:00');
});
