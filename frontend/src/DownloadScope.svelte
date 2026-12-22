<script lang="ts">
  import {hint} from './hint';
  import {onDestroy} from 'svelte';
  import {api} from './api';
  import type {DetailStrategy, DownloadSelection, DownloadCatalog, TeamOption} from './types';
  // One optional pre-fetch panel for every sport. League data (schedules, standings, box scores) always covers the
  // whole league. Game detail follows the sport's source: one file per season, on demand, or per team.
  export let sport: string;
  export let season: number;
  export let competition: string | undefined = undefined;
  export let teams: TeamOption[] = [];
  export let strategy: DetailStrategy = 'season_file';
  /** The analysis subject's team, preselected for per-team detail so the library shows its coverage. */
  export let initialTeam = '';
  export let disabled = false;
  export let onchange: (selection: DownloadSelection) => void;
  let kind: DownloadSelection['kind'] = strategy === 'per_team' && initialTeam ? 'team' : 'league';
  let identity = '';
  let preferred = kind === 'team' ? initialTeam : '';
  let catalog: DownloadCatalog | null = null;
  let loading = false;
  let error = '';
  let loadedKey = '';
  let version = 0;
  $: perTeam = strategy === 'per_team';
  $: if (!perTeam) kind = 'league';
  $: key = `${sport}:${competition ?? ''}:${season}`;
  $: choices = kind === 'team' ? catalog?.teams ?? teams : kind === 'conference' ? catalog?.conferences ?? [] : [];
  $: if (perTeam && kind !== 'league' && key !== loadedKey) void load(key);
  $: league = sport === 'soccer' ? 'competition' : sport === 'cfb' ? 'FBS and FCS' : sport === 'mbb' || sport === 'wbb' ? 'Division I' : 'league';
  $: notify(kind, identity, choices, loading, error, league);
  $: groupLabel = sport === 'soccer' ? 'Conference or group' : 'Conference';
  $: detail = sport === 'soccer' ? 'match details (team stats, lineups, events)' : 'game details (box scores by game, scoring plays, play-by-play)';

  function notify(mode: typeof kind, value: string, options: TeamOption[], pending: boolean, problem: string, scope: string) {
    const ready = mode === 'league' || Boolean(value && options.some(item => item.value === value) && !pending
      && (!problem || mode === 'team'));
    onchange({kind: mode, ready, label: mode === 'league' ? (perTeam ? 'League data only' : `Entire ${scope}`)
      : options.find(item => item.value === value)?.label ?? 'Choose a team or group',
      ...(mode === 'team' && value ? {team_ids: [value]} : {}),
      ...(mode === 'conference' && value ? {conference_id: value} : {})});
  }

  async function load(nextKey: string) {
    loadedKey = nextKey;
    const current = ++version;
    loading = true; error = ''; catalog = null; identity = '';
    try {
      const result = await api.downloadCatalog(sport, season, competition);
      if (current === version) {
        catalog = result;
        if (preferred && (result?.teams ?? teams).some(item => item.value === preferred)) identity = preferred;
        preferred = '';
      }
    } catch (problem) {
      if (current === version) {
        error = String(problem);
        if (preferred && teams.some(item => item.value === preferred)) identity = preferred;
      }
    } finally {if (current === version) loading = false;}
  }
  onDestroy(() => {version += 1;});
</script>

<section class="download-scope" aria-label="Download ahead" aria-busy={loading}>
  <div class="scope-intro"><strong>Download ahead (optional)</strong></div>
  <ul class="scope-tiers">
    <li><strong>League data</strong> Schedules, standings and box scores download for every team in the {league}, so league and conference ranks always work.</li>
    <li><strong>Game detail</strong>
      {#if strategy === 'on_demand'}Play-by-play is large, so it downloads only when an analysis needs it. To download it ahead, add it under Customize data sources.
      {:else if strategy === 'per_team'}The source sends {detail} one game at a time, so they download only for the teams you choose here, or for your analysis when it runs.
      {:else}Play-by-play is published as one file per season for the whole league, so it downloads whole.{/if}</li>
  </ul>
  {#if perTeam}
    <div class="scope-fields">
      <label>Game details for<select use:hint={'Which teams to download game details for now. Other teams download when a report needs them.'} bind:value={kind} disabled={disabled} on:change={() => {identity = '';}}>
        <option value="league">No teams (league data only)</option>
        <option value="team">{sport === 'cfb' ? 'A school' : 'A team'}</option>
        <option value="conference">{sport === 'soccer' ? 'A conference or group' : 'A conference'}</option>
      </select></label>
      {#if kind !== 'league'}
        <label>{kind === 'team' ? (sport === 'cfb' ? 'School' : 'Team') : groupLabel}
          <select use:hint={'Game details download for this choice only.'} bind:value={identity} disabled={disabled || loading || !choices.length}>
            <option value="">Choose {kind === 'team' ? (sport === 'cfb' ? 'a school' : 'a team') : `a ${groupLabel.toLowerCase()}`}</option>
            {#each choices as option}<option value={option.value}>{option.label}</option>{/each}
          </select>
        </label>
      {/if}
    </div>
    {#if loading}<p role="status">Checking groups and teams for the selected season…</p>{/if}
    {#if error}<div class="scope-error" role="status"><span>{error}{kind === 'team' && teams.length ? ' You can still select a listed team.' : ''}</span>
      <button type="button" disabled={disabled || loading} on:click={() => void load(key)}>Retry</button></div>{/if}
    {#if !loading && !error && catalog && kind === 'conference' && !choices.length}
      <p role="status">No conferences or groups are recorded for this season. Choose a team instead.</p>
    {/if}
    {#if kind === 'conference'}<small>Uses the teams that were in the conference in each season you chose. A whole conference is a larger download.</small>{/if}
  {/if}
</section>

<style>
  .download-scope {display:grid; gap:.4rem; margin:0; padding:.6rem .8rem; border:1px solid var(--line); border-radius:var(--radius-md); background:var(--color-surface-low); min-width:0;}
  .scope-intro strong {font-size:var(--text-base);}
  p {margin:.2rem 0 0; color:var(--color-text-secondary); font-size:var(--text-md); line-height:1.5;}
  .scope-tiers {display:grid; gap:.1rem; margin:0; padding-left:1.1rem; color:var(--color-text-secondary); font-size:var(--text-md); line-height:1.5;}
  .scope-tiers strong {color:var(--color-text-primary); font-weight:600;}
  .scope-fields {display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),24rem)); gap:.75rem;}
  label {display:grid; gap:.25rem; font-size:var(--text-md); font-weight:600;}
  select {width:100%; min-width:0; min-height:38px; padding:.4rem .65rem; border:1px solid var(--line); border-radius:var(--radius-sm); color:var(--color-text-primary); background:var(--color-surface-control); font:inherit;}
  small {color:var(--color-text-secondary); font-size:var(--text-sm); line-height:1.5;}
  .scope-error {display:flex; flex-wrap:wrap; align-items:center; gap:.75rem; font-size:var(--text-md);}
  .scope-error button {min-height:44px; padding:.5rem .8rem; color:var(--color-text-primary); background:var(--color-surface-control); border:1px solid var(--line); border-radius:var(--radius-sm);}
</style>
