<script lang="ts">
  import {hint} from '../hint';
  import {gameLabel} from '../reportText';
  import {onMount, onDestroy} from 'svelte';
  import {api} from '../api';
  import type {Evidence} from '../types';
  import PlayTablet from './PlayTablet.svelte';
  import TabletLoading from '../TabletLoading.svelte';
  import {NFL_TEAM_NAMES} from '../teamPalettes';
  export let play: Evidence;
  export let investigationId: string;
  export let onclose: () => void;
  let mounted = false;
  let version = 0;
  let loadedKey = '';
  let loading = false;
  let error = '';
  let detail: Awaited<ReturnType<typeof api.nflPlays>> | null = null;
  let selectedId = '';
  let filter = '';
  onMount(() => { mounted = true; });
  onDestroy(() => { version += 1; });
  async function load() {
    const current = ++version;
    const evidence = play;
    loading = true; error = '';
    try {
      const response = await api.nflPlays(investigationId, evidence.evidence_id);
      if (current !== version) return;
      detail = response;
      selectedId = String(evidence.play_id);
    } catch (problem) { if (current === version) error = String(problem); }
    finally { if (current === version) loading = false; }
  }
  $: key = `${investigationId}:${play.evidence_id}`;
  $: if (mounted && key !== loadedKey) {
    loadedKey = key; detail = null; filter = ''; selectedId = String(play.play_id); void load();
  }
  $: allPlays = detail?.plays ?? [play];
  $: visible = allPlays.filter(item => `${item.description} ${item.play_id} ${item.visualization?.possession_team ?? ''} ${item.visualization?.play_type ?? ''} ${item.visualization?.passer ?? ''} ${item.visualization?.receiver ?? ''} ${item.visualization?.rusher ?? ''}`.toLowerCase().includes(filter.toLowerCase()));
  $: if (visible.length && !visible.some(item => String(item.play_id) === selectedId)) selectedId = String(visible[0].play_id);
  $: selected = allPlays.find(item => String(item.play_id) === selectedId) ?? play;
  $: index = visible.findIndex(item => String(item.play_id) === selectedId);
  $: home = play.visualization?.home_team_abbreviation ?? play.game_id?.split('_')[3];
  $: away = play.visualization?.away_team_abbreviation ?? play.game_id?.split('_')[2];
  $: matchup = home && away ? `${NFL_TEAM_NAMES[away] ?? away} at ${NFL_TEAM_NAMES[home] ?? home}` : gameLabel(play);
</script>

<section class="nfl-game-browser" aria-label="NFL game play browser">
  <header><div><small>NFL · RECORDED GAME CONTEXT</small><h3>{matchup}</h3>
    <p>{play.season ?? ''}{play.visualization?.week != null ? ` · Week ${play.visualization.week}` : ''}</p></div>
    <button class="close-browser" type="button" use:hint={'Close the play view'} on:click={onclose} aria-label="Close NFL game browser">×</button></header>
  <p class="context-note">Look through every recorded play in this game. This does not change the report.</p>
  {#if visible.length}
    <div class="selection-heading"><strong>{selected.play_id === play.play_id ? 'Play used in the report' : 'Another play from this game, not used in the report'}</strong>
      <button class="return-cited" type="button" use:hint={'Go back to the play the report used.'} on:click={() => { filter = ''; selectedId = String(play.play_id); }}>Return to the report’s play</button></div>
  {/if}
  {#if loading}<TabletLoading sport="nfl" message="Loading game context…" detail="Loading recorded NFL game plays… The report’s play is shown below." compact/>{/if}
  {#if error}<p role="alert">{error} <button type="button" on:click={() => void load()}>Retry game plays</button></p>{/if}
  {#if detail}<p>{detail.coverage}. {detail.message ?? ''}
    {#if detail.retryable}<button type="button" on:click={() => void load()}>Retry game plays</button>{/if}</p>{/if}
  <div class="play-controls">
    <label>Search game plays<input use:hint={'Only plays that contain this text stay in the list.'} bind:value={filter} placeholder="Player, team, play type or description"/></label>
    <label>Select game play<select use:hint={'Pick a play to draw it below.'} bind:value={selectedId} disabled={loading || !visible.length}>
      {#each visible as item}<option value={String(item.play_id)}>Q{item.visualization?.quarter ?? '?'} {item.visualization?.clock ?? ''} · {(item.description ?? 'Recorded play').slice(0, 110)}</option>{/each}
    </select></label>
    <button type="button" use:hint={'Go to the previous play in this game.'} disabled={loading || index <= 0} on:click={() => selectedId = String(visible[index - 1].play_id)}>Previous play</button>
    <button type="button" use:hint={'Go to the next play in this game.'} disabled={loading || index < 0 || index >= visible.length - 1} on:click={() => selectedId = String(visible[index + 1].play_id)}>Next play</button>
  </div>
  {#if !visible.length}<p>No recorded game plays match this search.</p>
    <button class="return-cited" type="button" use:hint={'Go back to the play the report used.'} on:click={() => { filter = ''; selectedId = String(play.play_id); }}>Return to the report’s play</button>
  {:else}
    <PlayTablet play={selected}/>
  {/if}
</section>

<style>
  .nfl-game-browser { padding: 20px; border: 1px solid #315063; background: #071724; margin-top: 12px; min-width: 0; }
  header { display: flex; justify-content: space-between; gap: 20px; align-items: flex-start; }
  header > div { min-width: 0; }
  h3 { margin: 8px 0; font-size: var(--text-lg); line-height: 1.4; }
  p, small { color: #94afbf; }
  p { font-size: var(--text-sm); line-height: 1.6; }
  header p { margin: 8px 0 0; }
  small { font-size: var(--text-2xs); letter-spacing: .08em; }
  .context-note { margin: 20px 0; }
  .selection-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; font-size: var(--text-sm); }
  .play-controls { display: grid; grid-template-columns: minmax(160px, .8fr) minmax(240px, 2.4fr) auto auto; gap: 12px; align-items: end; margin: 18px 0; }
  label { display: flex; flex-direction: column; gap: 6px; font-size: var(--text-xs); min-width: 0; color: #e6f3fa; }
  select, input { box-sizing: border-box; width: 100%; min-width: 0; height: 40px; padding: 9px; background: #102336; color: #e6f3fa; border: 1px solid #315063; border-radius: var(--radius-xs); font: inherit; }
  button { min-height: 36px; padding: 8px 12px; border: 1px solid #315063; border-radius: var(--radius-xs); background: #102336; color: #e6f3fa; font: inherit; font-size: var(--text-xs); cursor: pointer; }
  .play-controls > button { height: 40px; white-space: nowrap; }
  button:hover:not(:disabled) { border-color: var(--mint, #7ce1c4); background: #173346; }
  button:disabled { opacity: .4; cursor: default; }
  input:focus-visible, select:focus-visible, button:focus-visible { outline: 2px solid var(--mint, #7ce1c4); outline-offset: 2px; }
  .close-browser { width: 36px; height: 36px; flex: 0 0 36px; padding: 0; font-size: var(--text-xl); }
  .return-cited { color: var(--mint, #7ce1c4); }
  @media (max-width: 850px) { .play-controls { grid-template-columns: 1fr 1fr; } .play-controls label { grid-column: 1 / -1; } }
  @media (max-width: 480px) { .nfl-game-browser { padding: 12px; } .play-controls { gap: 10px; } .play-controls label:first-child { grid-column: 1 / -1; } }
</style>
