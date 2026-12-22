<script lang="ts">
  import HelpTip from '../HelpTip.svelte';
  import {FOOTBALL} from '../glossary';
  import {hint} from '../hint';
  import {fieldLabel} from '../metricFormat';
  import {onMount, onDestroy} from 'svelte';
  import type {Evidence} from '../types';
  import {api} from '../api';
  import CFBPlayTablet from './CFBPlayTablet.svelte';
  import TabletLoading from '../TabletLoading.svelte';
  export let play: Evidence;
  export let investigationId: string;
  export let onclose: () => void;
  const statLabel = (key: string) => fieldLabel(key.replace(/^def_/, 'defensive_'));
  let loading = false;
  let detailError = '';
  let detail: Awaited<ReturnType<typeof api.cfbPlays>> | null = null;
  let mounted = false;
  let loadedEvidenceId = '';
  let requestVersion = 0;
  let selectedId = '';
  let filter = '';
  onMount(() => {mounted = true;});
  onDestroy(() => {requestVersion += 1;});
  async function loadPlays() {
    const evidenceId = play.evidence_id;
    const version = ++requestVersion;
    loading = true; detailError = '';
    try {
      const response = await api.cfbPlays(investigationId, evidenceId);
      if (play.evidence_id === evidenceId && version === requestVersion) {
        detail = response;
        selectedId = (response.plays.find(event => event.id === String(play.visualization?.cfb_statistics?.selected_play?.id ?? play.play_id))
          ?? response.plays.find(event => event.down != null && event.down > 0 && !/kickoff|punt|field goal|extra point/i.test(event.play_type ?? ''))
          ?? response.plays[0])?.id ?? '';
      }
    } catch (problem) { if (play.evidence_id === evidenceId && version === requestVersion) detailError = String(problem); }
    finally { if (play.evidence_id === evidenceId && version === requestVersion) loading = false; }
  }
  $: if (mounted && play.evidence_id !== loadedEvidenceId) {
    loadedEvidenceId = play.evidence_id; detail = null; detailError = ''; selectedId = ''; filter = ''; void loadPlays();
  }
  $: context = play.visualization;
  $: rows = context?.cfb_statistics?.rows ?? [];
  $: events = context?.cfb_scoring_events ?? [];
  $: visiblePlays = detail?.plays.filter(event => `${event.text} ${event.play_type} ${event.id}`.toLowerCase().includes(filter.toLowerCase())) ?? [];
  $: if (visiblePlays.length && !visiblePlays.some(event => event.id === selectedId)) selectedId = visiblePlays[0].id;
  $: selected = detail?.plays.find(event => event.id === selectedId);
  $: selectedIndex = visiblePlays.findIndex(event => event.id === selectedId);
  $: leaderboard = context?.cfb_statistics?.covered_team_epa ?? [];
</script>
<section class="cfb-game" aria-label="College-football game evidence">
  <header><div><small>COLLEGE FOOTBALL · RECORDED GAME CONTEXT</small><h3>{play.description}</h3>
    <p>{[play.season, context?.game_date?.slice(0, 10)].filter(Boolean).join(' · ')}</p></div>
    <button type="button" aria-label="Close game evidence" use:hint={'Close the game view'} on:click={onclose}>×</button></header>
  <p>Box scores and scoring plays are recorded. Player positions in the drawings are estimates.</p>
  {#if play.play_id !== 0}
    <p><strong>Selected play · {play.selection_metric ?? 'Recorded context'}</strong> · {play.evidence_role ?? 'example'}</p>
    <p>{play.selection_reason}</p>
  {/if}
  {#each rows as row}
    <p>Recorded school: {context?.cfb_statistics?.schools?.[String(row.team_id)] ?? `ESPN team ${row.team_id ?? 'not recorded'}`}</p>
    <dl>{#each Object.entries(row).filter(([key]) => !['game_id', 'season', 'team_id', 'athlete_id'].includes(key)) as [key, value]}
      <div><dt>{statLabel(key)}</dt><dd>{value ?? 'Not recorded'}</dd></div>
    {/each}</dl>
  {/each}
  <h4>Scoring plays</h4>
  {#if events.length}<ol>{#each events as event}<li>Q{event.quarter ?? '?'} {event.clock ?? ''} · {event.text}</li>{/each}</ol>
  {:else}<p>No scoring-event section was recorded in this snapshot.</p>{/if}
  {#if loading}<TabletLoading sport="cfb" detail="Loading recorded plays and participants…"/>{/if}
  {#if detailError}<p role="alert">{detailError} <button type="button" on:click={() => void loadPlays()}>Retry play detail</button></p>{/if}
  {#if detail}
    <p>{detail.coverage}. {detail.message ?? ''}</p>
    <div class="play-controls">
      <label>Search recorded plays<input use:hint={'Only plays that contain this text stay in the list.'} bind:value={filter} placeholder="Player, play type or description"/></label>
      <label>Select recorded play<select use:hint={'Pick a play to draw it below.'} bind:value={selectedId}>
        {#each visiblePlays as event}<option value={event.id}>Q{event.quarter ?? '?'} {event.clock ?? ''} · {(event.text ?? event.play_type ?? event.id).slice(0, 110)}</option>{/each}
      </select></label>
      <button type="button" use:hint={'Go to the previous play in this game.'} disabled={selectedIndex <= 0} on:click={() => selectedId = visiblePlays[selectedIndex - 1].id}>Previous play</button>
      <button type="button" use:hint={'Go to the next play in this game.'} disabled={selectedIndex < 0 || selectedIndex >= visiblePlays.length - 1} on:click={() => selectedId = visiblePlays[selectedIndex + 1].id}>Next play</button>
    </div>
    {#if !visiblePlays.length}<p>No recorded plays match this filter.</p>{/if}
    {#if selected && visiblePlays.some(event => event.id === selected.id)}<CFBPlayTablet event={selected} season={play.season} teams={detail.teams ?? []} roster={detail.game_roster ?? []}/>{/if}
  {/if}
  {#if leaderboard.length}
    <h4>Offensive EPA per play, by school</h4>
    <p>Covers only the games prepared for this report, so it is not a national or conference ranking. Schools differ in games played and opponents.</p>
    <p class="table-hint">Swipe horizontally to see all columns.</p>
    <!-- This overflow region needs keyboard focus for horizontal scrolling. -->
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <div class="table-scroll" role="region" aria-label="Offensive EPA comparison table" tabindex="0">
    <table><thead><tr><th>School</th><th><HelpTip term label="EPA/play" text={FOOTBALL.epa}/></th><th>Plays counted</th><th>Games counted</th></tr></thead>
      <tbody>{#each leaderboard as entry}<tr><td>{entry.team_name ?? detail?.teams?.find(team => team.id === entry.team_id)?.name ?? context?.cfb_statistics?.schools?.[entry.team_id] ?? `ESPN team ${entry.team_id}`}</td>
        <td>{entry.epa_per_play.toFixed(3)}</td><td>{entry.plays}</td><td>{entry.games}</td></tr>{/each}</tbody></table></div>
  {:else}<p>To compare EPA between schools here, run a report that uses an EPA metric.</p>{/if}
</section>
<style>
  .table-scroll {overflow-x:auto; max-width:100%;} .table-hint {font-size:var(--text-xs);} .table-scroll table {min-width:440px;}
  @media(max-width:650px) {header {flex-wrap:wrap;} .cfb-game {padding:12px; min-width:0;} .play-controls label {min-width:0; width:100%;} select,input {width:100%; min-width:0; box-sizing:border-box;}}
  .cfb-game {padding: 12px 16px; border: 1px solid #315063; background: #071724; margin-top: 8px;}
  header {display: flex; align-items: flex-start; justify-content: space-between; gap: 20px;} h3 {margin: 2px 0;} p, small, dt {color: #94afbf;} p {margin: 4px 0;} p, dt, dd {font-size: var(--text-sm);}
  dl {display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 6px;} dl div {padding: 6px 10px; background: #102336;}
  dd {margin: 2px 0 0;} li {margin: 4px 0;}
  .play-controls {display: flex; flex-wrap: wrap; gap: 12px; align-items: end;}
  label {display: flex; flex-direction: column; gap: 6px; font-size: var(--text-xs); min-width: 180px; max-width: 100%;}
  select, input {padding: 9px; background: #102336; color: #e6f3fa; border: 1px solid #315063; max-width: 100%;}
  table {width: 100%; border-collapse: collapse; font-size: var(--text-sm);} th, td {padding: 5px 9px; text-align: left; border-bottom: 1px solid #315063;}
</style>
