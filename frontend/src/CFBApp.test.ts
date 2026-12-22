import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/svelte';
import {afterEach, expect, it, vi} from 'vitest';
import App from './App.svelte';

afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.restoreAllMocks(); window.history.replaceState({}, '', '/'); });

it.each(['analysis', 'school download', 'conference download', 'player selection', 'head-to-head', 'player head-to-head'])(
  'keeps CFB subject selection first and scopes the %s workflow', async (workflow) => {
  const storage = new Map<string, string>();
  vi.stubGlobal('localStorage', {getItem: (key: string) => storage.get(key) ?? null,
                               setItem: (key: string, value: string) => storage.set(key, value)});
  vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
  let submitted: any = null;
  let downloaded: any = null;
  const response = (value: unknown) => new Response(JSON.stringify(value), {headers: {'content-type': 'application/json'}});
  const fetch = vi.fn(async (input: string, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost');
    if (url.pathname === '/api/health') return response({status: 'ready'});
    if (url.pathname === '/api/capabilities') return response({providers: ['ollama'], sports: ['nfl', 'cfb'], job_progress_transport: 'stream'});
    if (url.pathname === '/api/sports') return response([{value: 'nfl', label: 'NFL', available: true}, {value: 'cfb', label: 'College Football', available: true}]);
    if (url.pathname.endsWith('/options')) {
      const sport = url.pathname.split('/')[3];
      return response({sport, teams: [], available_seasons: sport === 'cfb' ? [] : [2024, 2025], syncable_seasons: [],
        metrics: [{value: 'win_rate', label: 'Win rate', category: 'results', analysis_domain: 'results', available_seasons: [], subject_types: ['team']}],
        default_metrics: ['win_rate'], default_metrics_by_domain: {results: ['win_rate']},
        analysis_domains: [{value: 'results', label: 'Results', description: 'Recorded results', subject_type: 'team'}],
        subject_types: sport === 'cfb' ? [{value: 'team', label: 'Team'}, {value: 'player', label: 'Player'}] : [{value: 'team', label: 'Team'}], split_dimensions: [],
        comparison_windows: [{value: 'full_seasons', label: 'Full seasons', description: 'Compare recorded games'},
                             {value: 'head_to_head', label: 'Head-to-head', description: 'Compare two schools'}],
        syncable_datasets: ['league_schedules', 'schedules', 'team_stats', 'rosters'],
        dataset_min_seasons: {league_schedules: null, schedules: null, team_stats: null, rosters: null},
        week_values: [1, 2], data_setup: {required_datasets: ['league_schedules', 'schedules'], recommended_datasets: ['team_stats', 'rosters'],
                                       descriptions: {schedules: 'Schedule'}, label: 'Selected college data', description: 'Prepared on demand',
                                       league_datasets: ['league_schedules'], detail_datasets: ['schedules', 'team_stats', 'rosters'],
                                       detail_strategy: sport === 'cfb' ? 'per_team' : 'season_file'}});
    }
    if (url.pathname === '/api/sports/cfb/catalog') {
      if (!url.searchParams.has('season')) return response({seasons: [2025, 2024], conferences: [], teams: []});
      if (!url.searchParams.has('subdivision')) return response({subdivisions: [{value: 'fbs', label: 'FBS'}, {value: 'fcs', label: 'FCS'}]});
      return response({conferences: [{value: '8', label: 'Selected Conference'}],
                       teams: url.searchParams.has('conference_id') ? [{value: '1', label: 'Selected School'}, {value: '2', label: 'Other School'}] : [], cached: true});
    }
    if (url.pathname === '/api/sports/cfb/download-catalog') return response({teams: [{value: '1', label: 'Selected School'}],
      conferences: [{value: 'cfb:selected', label: 'Selected Conference'}], divisions: []});
    if (url.pathname === '/api/sports/cfb/players') return response(url.searchParams.get('team_id') === '2'
      ? [{player_id: '20', name: 'Other Player', teams: ['2'], positions: ['QB'], seasons: [2025]}]
      : [{player_id: '10', name: 'School Player', teams: ['1'], positions: ['QB'], seasons: [2025, 2024]}]);
    if (url.pathname === '/api/sports/cfb/players/10/seasons') return response({seasons: [2025, 2024]});
    if (url.pathname === '/api/datasets/cfb/sync-stream' && init?.method === 'POST') {
      downloaded = JSON.parse(String(init.body));
      return new Response('data: {"stage":"complete","message":"Data downloaded","progress":1}\n\n', {headers: {'content-type': 'text/event-stream'}});
    }
    if (url.pathname === '/api/datasets') return response([{manifest_id: 'missing-roster', sport: 'cfb', partition_key: 'team:1',
      dataset: 'rosters', season: 2025, row_count: 0, sha256: 'empty', acquired_at: '2026-10-13T19:00:00Z', columns: [],
      availability: 'source_unavailable', availability_message: 'No recorded roster is available for this school/season',
      coverage: {expected_matches: 1, completed_matches: 0}}]);
    if (url.pathname === '/api/investigations') return response(url.searchParams.get('sport') === 'cfb' ? [{
      run: {investigation_id: 'saved-school', sport: 'cfb', question: 'Saved college comparison',
        subject: {type: 'team', id: '1', display_name: 'Selected School'}, created_at: '2026-10-13T19:00:00Z',
        scope: {team: '1', season_type: 'REG', baseline: {season: 2024, weeks: [1, 22]}, comparison: {season: 2025, weeks: [1, 22]}}},
      summary: 'Recorded comparison', fallback_used: true,
    }] : []);
    if (url.pathname === '/api/investigations/stream' && init?.method === 'POST') {
      submitted = JSON.parse(String(init.body));
      return new Response('data: {"stage":"preparing","message":"Preparing selected school games","progress":0.15}\n\n',
                          {headers: {'content-type': 'text/event-stream'}});
    }
    return response([]);
  });
  vi.stubGlobal('fetch', fetch);
  render(App);
  const collegeTab = await screen.findByRole('button', {name: 'College Football'});
  // Downloads live in the Data library, so the setup page holds only the numbered steps.
  expect(document.getElementById('data-setup')).toBeNull();
  await fireEvent.click(collegeTab);
  await screen.findByText('Saved college comparison');
  expect(document.querySelector('.recent-subject-badge img')?.getAttribute('src')).toBe('https://a.espncdn.com/i/teamlogos/ncaa/500/1.png');
  await screen.findByRole('option', {name: 'Selected Conference'});
  const kind = screen.getByRole('region', {name: 'What kind of report?'});
  const subject = screen.getByRole('region', {name: 'Who do you want to understand?'});
  expect(kind.compareDocumentPosition(subject) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(subject.compareDocumentPosition(document.getElementById('comparison-heading')!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(kind.querySelector('.step-label')?.textContent).toBe('1Report type');
  expect(subject.querySelector('.step-label')?.textContent).toBe('2Subject');
  expect(subject.querySelector('#sport-team')).toBeNull(); // School selection is the single team control.
  expect(document.querySelector('.analysis-brief')?.textContent).toContain('Choose a school first');
  if (workflow.includes('download')) {
    await fireEvent.click(screen.getByRole('button', {name: 'Data library'}));
    await screen.findByRole('heading', {level: 1, name: 'Data library'});
    const dataSetup = document.getElementById('data-setup')!;
    // One Download ahead panel: league data covers every school; game details download per school or conference.
    expect(screen.queryByRole('heading', {name: 'Choose a school'})).toBeNull();
    const school = workflow === 'school download';
    await fireEvent.change(screen.getByLabelText('Game details for'), {target: {value: school ? 'team' : 'conference'}});
    await screen.findByRole('option', {name: school ? 'Selected School' : 'Selected Conference'});
    expect((dataSetup.querySelector('.download-data-button') as HTMLButtonElement).disabled).toBe(true);
    await fireEvent.change(screen.getByLabelText(school ? 'School' : 'Conference'), {target: {value: school ? '1' : 'cfb:selected'}});
    await waitFor(() => expect((dataSetup.querySelector('.download-data-button') as HTMLButtonElement).disabled).toBe(false));
    await fireEvent.click(dataSetup.querySelector('.download-data-button')!);
    await waitFor(() => expect(downloaded).not.toBeNull());
    expect(downloaded).toMatchObject(school ? {team_ids: ['1']} : {conference_id: 'cfb:selected'});
    expect(downloaded.datasets).toEqual(expect.arrayContaining(['league_schedules', 'schedules']));
    return;
  }
  if (workflow === 'player selection' || workflow === 'player head-to-head') {
    await fireEvent.click(screen.getByRole('button', {name: 'Player'}));
    expect((screen.getByRole('combobox', {name: 'Player'}) as HTMLInputElement).disabled).toBe(true);
  }
  await fireEvent.change(screen.getByLabelText('Conference'), {target: {value: '8'}});
  await screen.findByRole('option', {name: 'Selected School'});
  expect(fetch.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
  await fireEvent.change(screen.getByLabelText('School'), {target: {value: '1'}});
  if (workflow === 'player selection' || workflow === 'player head-to-head') {
    await waitFor(() => expect(fetch.mock.calls.some(([input]) => String(input).includes('/cfb/players?'))).toBe(true));
    const player = screen.getByRole('combobox', {name: 'Player'});
    expect((player as HTMLInputElement).disabled).toBe(false);
    await fireEvent.focus(player);
    await fireEvent.mouseDown(await screen.findByRole('option', {name: /School Player/}));
    await waitFor(() => expect(fetch.mock.calls.some(([input]) => String(input).includes('/cfb/players/10/seasons'))).toBe(true));
    expect((player as HTMLInputElement).value).toContain('School Player');
    expect(fetch.mock.calls.filter(([input]) => String(input).includes('/cfb/players?')).every(([input]) => String(input).includes('team_id=1'))).toBe(true);
    if (workflow === 'player head-to-head') {
      await fireEvent.click(screen.getByRole('button', {name: /Head-to-head/}));
      const schools = await waitFor(() => {
        const found = screen.getAllByLabelText('School') as HTMLSelectElement[];
        expect(found[1]?.disabled).toBe(false);
        return found;
      });
      await fireEvent.change(schools[1], {target: {value: '2'}});
      await waitFor(() => expect(fetch.mock.calls.some(([input]) => String(input).includes('team_id=2'))).toBe(true));
      const compare = screen.getByRole('combobox', {name: 'Compare with'});
      await fireEvent.focus(compare);
      await fireEvent.mouseDown(await screen.findByRole('option', {name: /Other Player/}));
      // This fixture has no player metrics, so the run itself stays blocked; the subjects are what is checked here.
      expect((await screen.findAllByText('Subjects selected')).length).toBeGreaterThan(0);
      expect(document.querySelector('.analysis-brief')?.textContent).toContain('School Player vs Other Player');
      return;
    }
    expect(downloaded).toBeNull();
    expect(submitted).toBeNull();
    return;
  }
  if (workflow === 'head-to-head') {
    await fireEvent.click(screen.getByRole('button', {name: /Head-to-head/}));
    // A second school browser picks the other school, starting from the first school's conference.
    const schools = await waitFor(() => {
      const found = screen.getAllByLabelText('School') as HTMLSelectElement[];
      expect(found).toHaveLength(2);
      expect(found[1].disabled).toBe(false);
      return found;
    });
    await fireEvent.change(schools[1], {target: {value: '1'}});
    expect(await screen.findByText('Choose a different school from the first one.')).toBeTruthy();
    await fireEvent.change(schools[1], {target: {value: '2'}});
    await fireEvent.input(screen.getByLabelText('What do you want to know?'), {target: {value: 'Which school won more often?'}});
    await waitFor(() => expect((screen.getByRole('button', {name: /Run analysis/}) as HTMLButtonElement).disabled).toBe(false));
    await fireEvent.click(screen.getByRole('button', {name: /Run analysis/}));
    await waitFor(() => expect(submitted?.sport).toBe('cfb'));
    expect(submitted.subject).toMatchObject({type: 'team', id: '1'});
    expect(submitted.comparison_subject).toMatchObject({type: 'team', id: '2', display_name: 'Other School'});
    expect(submitted.scope).toMatchObject({comparison_design: 'head_to_head', baseline: {season: 2025}, comparison: {season: 2025}});
    return;
  }
  await fireEvent.click(await screen.findByRole('button', {name: 'Show 5 more examples'}));
  const coverageQuestion = screen.getByRole('button', {name: /How reliable is the results trend given unequal game counts/});
  await fireEvent.click(coverageQuestion);
  expect((screen.getByLabelText('What do you want to know?') as HTMLTextAreaElement).value).toBe(coverageQuestion.textContent?.trim());
  await waitFor(() => expect(document.querySelector('.analysis-brief')?.textContent).not.toContain('Choose a school first'));
  // The Data library shows this school's coverage; returning keeps the school and the question.
  await fireEvent.click(screen.getByRole('button', {name: 'Open data library'}));
  expect(window.location.hash).toBe('#/data');
  // The Download ahead panel starts on the analysis school, so the library shows that school's coverage.
  await waitFor(() => expect((screen.getByLabelText('School') as HTMLSelectElement).value).toBe('1'));
  const season = await screen.findByRole('checkbox', {name: '2025 season'});
  if (!(season as HTMLInputElement).checked) await fireEvent.click(season);
  await screen.findByText('Limited source coverage · recheck hourly');
  expect(screen.getByText('2025: No recorded roster is available for this school/season')).toBeTruthy();
  await fireEvent.click(screen.getByRole('button', {name: 'New analysis'}));
  expect(window.location.hash).toBe('');
  await waitFor(() => expect((screen.getByLabelText('School') as HTMLSelectElement).value).toBe('1'));
  expect((screen.getByLabelText('What do you want to know?') as HTMLTextAreaElement).value).toBe(coverageQuestion.textContent?.trim());
  await waitFor(() => expect((screen.getByRole('button', {name: /Run analysis/}) as HTMLButtonElement).disabled).toBe(false));
  await fireEvent.click(screen.getByRole('button', {name: /Run analysis/}));
  await waitFor(() => expect(submitted?.sport).toBe('cfb'));
  expect(submitted.subject).toMatchObject({type: 'team', id: '1'});
  expect(submitted.scope).toMatchObject({team: '1', baseline: {season: 2024}, comparison: {season: 2025}});
  expect(fetch.mock.calls.some(([url]) => String(url).includes('/sync') || String(url).includes('/players'))).toBe(false);
}, 15_000);
