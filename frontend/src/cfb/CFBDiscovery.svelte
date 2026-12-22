<script lang="ts">
  import {onMount, onDestroy} from 'svelte';
  import {api} from '../api';
  import {hint} from '../hint';
  import type {TeamOption} from '../types';
  export let initialSeason: number;
  export let initialSubdivision = 'fbs';
  export let initialConference = '';
  export let initialTeam = '';
  export let disabled = false;
  export let onchange: (selection: {season: number; seasons: number[]; teams: TeamOption[]; team: string; subdivision: string; conference: string; conferenceLabel: string; loading: boolean; error: string}) => void;
  let seasons: number[] = [];
  let season = initialSeason;
  let subdivision = initialSubdivision;
  let subdivisions: TeamOption[] = [];
  let conferences: TeamOption[] = [];
  let conference = initialConference;
  let teams: TeamOption[] = [];
  let team = initialTeam;
  let loading = true;
  let error = '';
  let version = 0;
  function notify() { onchange({season, seasons, teams, team, subdivision, conference,
    conferenceLabel: conferences.find(option => option.value === conference)?.label ?? '', loading, error}); }
  async function load(reset: boolean) {
    const current = ++version;
    if (reset) { teams = []; team = ''; }
    loading = true; error = ''; notify();
    try {
      if (!seasons.length) {
        const catalog = await api.cfbCatalog();
        if (current !== version) return;
        seasons = catalog.seasons ?? [];
        if (!seasons.includes(season)) season = seasons[0];
        if (!season) throw new Error('No verified college-football seasons are available.');
      }
      const root = await api.cfbCatalog(season);
      if (current !== version) return;
      subdivisions = root.subdivisions ?? [];
      const catalog = await api.cfbCatalog(season, subdivision, conference || undefined);
      if (current !== version) return;
      conferences = catalog.conferences; teams = catalog.teams;
      if (conference && !conferences.some(option => option.value === conference)) {
        conference = ''; teams = []; team = '';
      } else if (team && !teams.some(option => option.value === team)) {
        team = '';
      }
    } catch (problem) {
      if (current === version) error = String(problem);
    } finally {
      if (current === version) { loading = false; notify(); }
    }
  }
  onMount(() => { void load(false); });
  onDestroy(() => { version += 1; });
</script>

<div class="cfb-discovery" aria-busy={loading}>
  <label>Browse season<select use:hint={'Conferences change over time. This season decides which conferences and schools are listed.'} bind:value={season} disabled={disabled || !seasons.length}
    on:change={() => { conference = ''; void load(true); }}>
    {#each seasons as year}<option value={year}>{year}</option>{/each}
  </select></label>
  <label>Subdivision<select use:hint={'FBS is the top level of Division I football; FCS is the level below it.'} bind:value={subdivision} disabled={disabled || !subdivisions.length}
    on:change={() => { conference = ''; void load(true); }}>
    {#each subdivisions as option}<option value={option.value}>{option.label}</option>{/each}
  </select></label>
  <label>Conference<select use:hint={'Choose a conference to list its schools.'} bind:value={conference} disabled={disabled || loading || !conferences.length} on:change={() => void load(true)}>
    <option value="">Choose a conference or independents</option>
    {#each conferences as option}<option value={option.value}>{option.label}</option>{/each}
  </select></label>
  <label>School<select use:hint={'The school the report is about, or whose players you want to see.'} bind:value={team} disabled={disabled || loading || !teams.length} on:change={notify}>
    <option value="">Choose a school</option>
    {#each teams as option}<option value={option.value}>{option.label}</option>{/each}
  </select></label>
  {#if loading}<p role="status">Loading the selected college-football directory…</p>
  {:else if error}<p role="alert">{error} <button type="button" on:click={() => void load(false)}>Retry</button></p>
  {:else}<p>Schools are listed under their {season} conference. Reports count nonconference games too.</p>{/if}
</div>

<style>
  .cfb-discovery {display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 12px; margin: 0 0 10px;}
  /* Same label and control treatment as the subject and time-frame fields in every other sport. */
  label {display: flex; flex-direction: column; gap: 4px; color: var(--color-text-secondary); font: 600 var(--text-sm) var(--font-sans);}
  select {min-height: 40px; padding: 8px 12px; background: var(--color-surface-input); color: var(--color-text-primary);
    border: 1px solid var(--color-border-control); border-radius: var(--radius-md); font: 14px var(--font-sans);
    letter-spacing: normal; text-transform: none;}
  p {grid-column: 1 / -1; margin: 0; font-size: var(--text-xs); color: var(--color-text-secondary);}
  button {margin-left: 8px;}
  @media (max-width: 640px) {.cfb-discovery {grid-template-columns: 1fr;}}
</style>
