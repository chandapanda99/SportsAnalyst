import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/svelte';
import {afterEach, expect, it, vi} from 'vitest';
import NBAGameTablet from './NBAGameTablet.svelte';
import {api} from '../api';
import type {Evidence, NBAGamePlays} from '../types';

afterEach(() => {cleanup(); vi.restoreAllMocks();});
const base = {sport: 'nba', home_team_abbreviation: 'BOS', away_team_abbreviation: 'LAL', home_team_name: 'Celtics',
  away_team_name: 'Lakers', game_date: '2024-11-01'};
const cited: Evidence = {evidence_id: 'cited', season: 2025, game_id: '401', play_id: 1, team: 'BOS',
  description: 'Jayson Tatum makes 26-foot three point jumper', evidence_role: 'supports_change', metric_value: 3,
  visualization: {...base, period: 1, clock: '11:42', home_score: 3, away_score: 0, player_name: 'Jayson Tatum',
    shooting_play: true, shot_result: 'Made', shot_x: 8, shot_y: 23, shot_coordinate_system: 'court_feet'}};
const context: Evidence = {evidence_id: 'context', season: 2025, game_id: '401', play_id: 3, team: 'LAL',
  description: 'LeBron James makes 2-foot layup', visualization: {...base, period: 2, clock: '8:00', home_score: 3,
    away_score: 2, player_name: 'LeBron James', shooting_play: true, shot_result: 'Made'}};
const response: NBAGamePlays = {plays: [cited, context], coverage: '2 recorded game events',
  box_score: {teams: [{team: 'BOS', points: 114, field_goals_made: 42, field_goals_attempted: 86, steals: null},
    {team: 'LAL', points: 110}], players: [{team: 'BOS', name: 'Jayson Tatum', points: 38, minutes: 36, assists: null}]}};

it('opens on the cited NBA event, browses game context, filters and returns without changing evidence', async () => {
  vi.spyOn(api, 'nbaPlays').mockResolvedValue(response);
  render(NBAGameTablet, {play: cited, investigationId: 'report', onclose: vi.fn()});
  expect(screen.getByRole('heading', {name: 'Lakers at Celtics'})).toBeTruthy();
  expect(screen.getByText('NBA · RECORDED GAME CONTEXT')).toBeTruthy();
  expect(screen.getByText('Event used in the report')).toBeTruthy();
  await waitFor(() => expect((screen.getByLabelText('Select game event') as HTMLSelectElement).disabled).toBe(false));
  expect((screen.getByLabelText('Select game event') as HTMLSelectElement).value).toBe('1');
  expect(screen.getByRole('region', {name: 'Team box score'}).textContent).toContain('42-86');
  expect(screen.getByRole('region', {name: 'Top players'}).textContent).toContain('Jayson Tatum');
  expect(screen.getByRole('region', {name: 'Game recap'})).toBeTruthy();
  await fireEvent.click(screen.getByRole('button', {name: 'Open event details'}));
  expect((screen.getByLabelText('Select game event') as HTMLSelectElement).value).toBe('1');
  await fireEvent.click(screen.getByRole('button', {name: 'Next event'}));
  expect(screen.getByRole('region', {name: /event 3/})).toBeTruthy();
  expect(screen.getByText('Another event from this game, not used in the report')).toBeTruthy();
  await fireEvent.input(screen.getByLabelText('Search game events'), {target: {value: 'not-an-event'}});
  expect(screen.getByText('No recorded game events match this search.')).toBeTruthy();
  await fireEvent.click(screen.getByRole('button', {name: 'Return to the report’s event'}));
  expect(screen.getByRole('region', {name: /event 1/})).toBeTruthy();
  expect(cited.evidence_role).toBe('supports_change');
});

it('ignores stale responses and keeps the cited event visible during a retryable failure', async () => {
  let resolveOld!: (value: NBAGamePlays) => void;
  const fetch = vi.spyOn(api, 'nbaPlays').mockImplementationOnce(() => new Promise(resolve => {resolveOld = resolve;}))
    .mockRejectedValueOnce(new Error('Game data unavailable')).mockResolvedValueOnce({plays: [context], coverage: 'Current game'});
  const view = render(NBAGameTablet, {play: cited, investigationId: 'report', onclose: vi.fn()});
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
  await view.rerender({play: context, investigationId: 'report', onclose: vi.fn()});
  await screen.findByRole('button', {name: 'Retry game events'});
  resolveOld({plays: [cited], coverage: 'Stale game'});
  await waitFor(() => expect(screen.queryByText(/Stale game/)).toBeNull());
  expect(screen.getByRole('region', {name: /event 3/})).toBeTruthy();
  await fireEvent.click(screen.getByRole('button', {name: 'Retry game events'}));
  await screen.findByText(/Current game/);
});
