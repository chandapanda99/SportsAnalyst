import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/svelte';
import {afterEach, expect, it, vi} from 'vitest';
import DownloadScope from './DownloadScope.svelte';

const {catalog} = vi.hoisted(() => ({catalog: vi.fn()}));
vi.mock('./api', () => ({api: {downloadCatalog: catalog}}));
afterEach(() => {cleanup(); vi.clearAllMocks();});

it('offers no team picker where game detail is a whole-league season file', () => {
  const onchange = vi.fn();
  render(DownloadScope, {sport:'nfl',season:2025,teams:[],strategy:'season_file',onchange});
  expect(screen.queryByLabelText('Game details for')).toBeNull();
  expect(screen.getByText(/one file per season for the whole league/)).toBeTruthy();
  expect(catalog).not.toHaveBeenCalled();
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({kind:'league',ready:true,label:'Entire league'}));
});

it('scopes per-team game details by school or season-specific conference and preselects the analysis school', async () => {
  catalog.mockResolvedValue({teams:[{value:'194',label:'Ohio State'}], conferences:[{value:'cfb:big-ten',label:'Big Ten'}], divisions:[]});
  const onchange = vi.fn();
  const result = render(DownloadScope, {sport:'cfb',season:2025,teams:[],strategy:'per_team',initialTeam:'194',onchange});
  await waitFor(() => expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({ready:true,team_ids:['194']})));
  await fireEvent.change(screen.getByLabelText('Game details for'), {target:{value:'conference'}});
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({ready:false}));
  await fireEvent.change(screen.getByLabelText('Conference'), {target:{value:'cfb:big-ten'}});
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({ready:true,conference_id:'cfb:big-ten'}));
  await result.rerender({sport:'cfb',season:2024,teams:[],strategy:'per_team',onchange});
  await waitFor(() => expect(catalog).toHaveBeenLastCalledWith('cfb',2024,undefined));
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({ready:false}));
  await fireEvent.change(screen.getByLabelText('Game details for'), {target:{value:'league'}});
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({kind:'league',ready:true,label:'League data only'}));
});

it('does not invent soccer groups and offers retry when discovery fails', async () => {
  catalog.mockRejectedValueOnce(new Error('Discovery unavailable'))
    .mockResolvedValue({teams:[{value:'10',label:'Recorded Club'}],conferences:[],divisions:[]});
  const onchange = vi.fn();
  render(DownloadScope, {sport:'soccer',season:2025,competition:'eng.1',teams:[],strategy:'per_team',onchange});
  await fireEvent.change(screen.getByLabelText('Game details for'), {target:{value:'conference'}});
  await waitFor(() => expect(screen.getByRole('button',{name:'Retry'})).toBeTruthy());
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({ready:false}));
  await fireEvent.click(screen.getByRole('button',{name:'Retry'}));
  await waitFor(() => expect(screen.getByText(/No conferences or groups are recorded/)).toBeTruthy());
  await fireEvent.change(screen.getByLabelText('Game details for'), {target:{value:'league'}});
  await fireEvent.change(screen.getByLabelText('Game details for'), {target:{value:'team'}});
  await fireEvent.change(screen.getByLabelText('Team'), {target:{value:'10'}});
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({ready:true,team_ids:['10']}));
});

it('downloads college basketball league data for all of Division I and play-by-play on demand', () => {
  const onchange = vi.fn();
  render(DownloadScope, {sport:'mbb',season:2026,teams:[],strategy:'on_demand',onchange});
  expect(screen.queryByLabelText('Game details for')).toBeNull();
  expect(screen.getByText(/every team in the Division I/)).toBeTruthy();
  expect(catalog).not.toHaveBeenCalled();
  expect(onchange).toHaveBeenLastCalledWith(expect.objectContaining({kind:'league',ready:true}));
});
