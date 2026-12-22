<script lang="ts">
  import HelpTip from '../HelpTip.svelte';
  import {BASKETBALL} from '../glossary';
  import {hint} from '../hint';
  import {onMount, onDestroy} from 'svelte';
  import {api} from '../api';
  import type {Evidence, NBAGamePlays} from '../types';
  import BasketballPlayTablet from './BasketballPlayTablet.svelte';
  import NBAGameRecap from './NBAGameRecap.svelte';
  import TabletLoading from '../TabletLoading.svelte';
  import {periodLabel, teamCode} from './nbaRecap';
  export let play: Evidence;
  export let investigationId: string;
  export let onclose: () => void;
  let mounted = false;
  let version = 0;
  let loadedKey = '';
  let loading = false;
  let error = '';
  let detail: NBAGamePlays | null = null;
  let selectedId = '';
  let filter = '';
  onMount(() => { mounted = true; });
  onDestroy(() => { version += 1; });
  async function load() {
    const current = ++version;
    const evidence = play;
    loading = true; error = '';
    try {
      const response = await api.nbaPlays(investigationId, evidence.evidence_id);
      if (current !== version) return;
      detail = response;
      selectedId = String(evidence.play_id);
    } catch (problem) { if (current === version) error = String(problem); }
    finally { if (current === version) loading = false; }
  }
  function returnToCited() { filter = ''; selectedId = String(play.play_id); }
  function select(id: string | number | undefined) { if (id != null) selectedId = String(id); }
  function openEvent(id: number) { filter = ''; selectedId = String(id); }
  function eventText(item: Evidence) {
    const visualization = item.visualization;
    return `${item.description ?? ''} ${item.play_id} ${item.team ?? ''} ${visualization?.event_type ?? ''} ${visualization?.player_name ?? ''} ${visualization?.secondary_player_name ?? ''}`.toLowerCase();
  }
  function stat(value?: number | null) { return value == null ? '—' : String(value); }
  function pair(made?: number | null, attempted?: number | null) { return made == null || attempted == null ? '—' : `${made}-${attempted}`; }
  $: key = `${investigationId}:${play.evidence_id}`;
  $: if (mounted && key !== loadedKey) {
    loadedKey = key; detail = null; filter = ''; selectedId = String(play.play_id); void load();
  }
  $: allPlays = detail?.plays ?? [play];
  $: visible = allPlays.filter(item => eventText(item).includes(filter.toLowerCase()));
  $: if (visible.length && !visible.some(item => String(item.play_id) === selectedId)) selectedId = String(visible[0].play_id);
  $: selected = allPlays.find(item => String(item.play_id) === selectedId) ?? play;
  $: index = visible.findIndex(item => String(item.play_id) === selectedId);
  $: home = play.visualization?.home_team_name ?? play.visualization?.home_team_abbreviation;
  $: away = play.visualization?.away_team_name ?? play.visualization?.away_team_abbreviation;
  $: college = (play.visualization?.sport ?? 'nba') !== 'nba';
  $: league = college ? 'College' : 'NBA';
  $: context = detail?.box_score?.context;
  $: ranked = (name: string | undefined, rank?: number | null) => rank ? `No. ${rank} ${name}` : name;
  $: matchup = home && away
    ? `${ranked(away, context?.away_rank)} ${context?.neutral_site ? 'vs.' : 'at'} ${ranked(home, context?.home_rank)}`
    : `Recorded ${league === 'NBA' ? 'NBA' : 'college'} game`;
  $: setting = context ? [context.event, context.conference_game === true ? 'Conference game' : context.conference_game === false ? 'Non-conference' : null,
    context.neutral_site ? 'Neutral site' : null, [context.venue, context.city].filter(Boolean).join(', ') || null,
    context.attendance ? `Attendance ${context.attendance.toLocaleString('en-US')}` : null].filter(Boolean).join(' · ') : '';
  $: label = (team: string) => teamCode(play, team);
  $: seasonSpan = play.season ? `${play.season - 1}–${String(play.season).slice(-2)}` : '';
  $: boxScore = detail?.box_score;
  // College players carry a team ID; the team rows hold the name for it.
  $: playerTeam = (team: string) => (college && boxScore?.teams.find(row => row.team === team)?.name) || label(team);
</script>

<section class="nba-game-browser" aria-label={`${league} game event browser`}>
  <header><div><small>{league.toUpperCase()} · RECORDED GAME CONTEXT</small><h3>{matchup}</h3>
    <p>{[seasonSpan, play.visualization?.game_date?.slice(0, 10)].filter(Boolean).join(' · ')}</p>
    {#if setting}<p class="game-setting">{setting}</p>{/if}</div>
    <button class="close-browser" type="button" use:hint={'Close the game view'} on:click={onclose} aria-label={`Close ${league === 'NBA' ? 'NBA' : 'college'} game browser`}>×</button></header>
  <p class="context-note">Look through every recorded event in this game. This does not change the report.</p>
  {#if loading}<TabletLoading sport="nba" message="Loading game context…" detail="Loading recorded {['mbb', 'wbb'].includes(play.visualization?.sport ?? '') ? 'college' : 'NBA'} game events… The report’s event is shown below." compact/>{/if}
  {#if error}<p role="alert">{error} <button type="button" on:click={() => void load()}>Retry game events</button></p>{/if}
  {#if detail}<p>{detail.coverage}. {detail.message ?? ''}
    {#if detail.retryable}<button type="button" on:click={() => void load()}>Retry game events</button>{/if}</p>{/if}
  {#if boxScore && (boxScore.teams.length || boxScore.players.length)}
    <h4>Box score</h4>
    <p class="table-hint">Swipe horizontally to see all columns.</p>
    <!-- This overflow region needs keyboard focus for horizontal scrolling. -->
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <div class="table-scroll" role="region" aria-label="Team box score" tabindex="0">
      <table><thead><tr><th>Team</th><th><HelpTip term label="PTS" text={BASKETBALL['PTS']}/></th><th><HelpTip term label="FG" text={BASKETBALL['FG']}/></th><th><HelpTip term label="3PT" text={BASKETBALL['3PT']}/></th><th><HelpTip term label="FT" text={BASKETBALL['FT']}/></th><th><HelpTip term label="REB" text={BASKETBALL['REB']}/></th><th><HelpTip term label="AST" text={BASKETBALL['AST']}/></th><th><HelpTip term label="STL" text={BASKETBALL['STL']}/></th><th><HelpTip term label="BLK" text={BASKETBALL['BLK']}/></th><th><HelpTip term label="TOV" text={BASKETBALL['TOV']}/></th></tr></thead>
        <tbody>{#each boxScore.teams as team}<tr><th scope="row">{college ? (team.name ?? label(team.team)) : team.team}</th><td>{stat(team.points)}</td>
          <td>{pair(team.field_goals_made, team.field_goals_attempted)}</td>
          <td>{pair(team.three_point_field_goals_made, team.three_point_field_goals_attempted)}</td>
          <td>{pair(team.free_throws_made, team.free_throws_attempted)}</td><td>{stat(team.rebounds)}</td><td>{stat(team.assists)}</td>
          <td>{stat(team.steals)}</td><td>{stat(team.blocks)}</td><td>{stat(team.turnovers)}</td></tr>{/each}</tbody></table>
    </div>
    {#if boxScore.players.length}
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <div class="table-scroll" role="region" aria-label="Top players" tabindex="0">
        <table><thead><tr><th>Player</th><th>Team</th><th><HelpTip term label="MIN" text={BASKETBALL['MIN']}/></th><th><HelpTip term label="PTS" text={BASKETBALL['PTS']}/></th><th><HelpTip term label="REB" text={BASKETBALL['REB']}/></th><th><HelpTip term label="AST" text={BASKETBALL['AST']}/></th><th><HelpTip term label="+/-" text={BASKETBALL['+/-']}/></th></tr></thead>
          <tbody>{#each boxScore.players as player}<tr><th scope="row">{player.name}{player.position ? ` · ${player.position}` : ''}</th>
            <td>{playerTeam(player.team)}</td><td>{stat(player.minutes)}</td><td>{stat(player.points)}</td><td>{stat(player.rebounds)}</td>
            <td>{stat(player.assists)}</td><td>{stat(player.plus_minus)}</td></tr>{/each}</tbody></table>
      </div>
    {/if}
    {#if boxScore.note}<p class="table-hint">{boxScore.note}</p>{/if}
  {/if}
  {#if detail && detail.plays.length > 1}
    <NBAGameRecap plays={detail.plays} citedId={play.play_id} season={play.season} onopen={openEvent}
      home={play.visualization?.home_team_abbreviation ?? 'Home'} away={play.visualization?.away_team_abbreviation ?? 'Away'}/>
  {/if}
  {#if visible.length}
    <div class="selection-heading"><strong>{String(selected.play_id) === String(play.play_id) ? 'Event used in the report' : 'Another event from this game, not used in the report'}</strong>
      <button class="return-cited" type="button" use:hint={'Go back to the event the report used.'} on:click={returnToCited}>Return to the report’s event</button></div>
  {/if}
  <div class="play-controls">
    <label>Search game events<input use:hint={'Only events that contain this text stay in the list.'} bind:value={filter} placeholder="Player, team, event type or description"/></label>
    <label>Select game event<select use:hint={'Pick an event to see it below.'} bind:value={selectedId} disabled={loading || !visible.length}>
      {#each visible as item}<option value={String(item.play_id)}>{item.visualization?.period ? periodLabel(item.visualization.period, item.visualization.sport ?? 'nba') : '?'} {item.visualization?.clock ?? ''} · {(item.description ?? 'Recorded event').slice(0, 110)}</option>{/each}
    </select></label>
    <button type="button" use:hint={'Go to the previous event in this game.'} disabled={loading || index <= 0} on:click={() => select(visible[index - 1]?.play_id)}>Previous event</button>
    <button type="button" use:hint={'Go to the next event in this game.'} disabled={loading || index < 0 || index >= visible.length - 1} on:click={() => select(visible[index + 1]?.play_id)}>Next event</button>
  </div>
  {#if !visible.length}<p>No recorded game events match this search.</p>
    <button class="return-cited" type="button" use:hint={'Go back to the event the report used.'} on:click={returnToCited}>Return to the report’s event</button>
  {:else}
    <BasketballPlayTablet play={selected} {onclose}/>
  {/if}
</section>

<style>
  .game-setting {margin-top:2px;color:var(--color-text-secondary);font-size:var(--text-sm);}
  .nba-game-browser { padding: 12px 16px; border: 1px solid #315063; background: #071724; margin-top: 8px; min-width: 0; }
  header { display: flex; justify-content: space-between; gap: 20px; align-items: flex-start; }
  header > div { min-width: 0; }
  h3 { margin: 2px 0; font-size: var(--text-lg); line-height: 1.4; }
  h4 { margin: 12px 0 4px; font-size: var(--text-md, var(--text-sm)); }
  p, small { color: #94afbf; }
  p { font-size: var(--text-sm); line-height: 1.6; }
  header p { margin: 0; }
  small { font-size: var(--text-2xs); letter-spacing: .08em; }
  p, .context-note { margin: 6px 0; }
  .selection-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; font-size: var(--text-sm); margin-top: 12px; }
  .play-controls { display: grid; grid-template-columns: minmax(160px, .8fr) minmax(240px, 2.4fr) auto auto; gap: 12px; align-items: end; margin: 10px 0; }
  label { display: flex; flex-direction: column; gap: 6px; font-size: var(--text-xs); min-width: 0; color: #e6f3fa; }
  select, input { box-sizing: border-box; width: 100%; min-width: 0; height: 40px; padding: 9px; background: #102336; color: #e6f3fa; border: 1px solid #315063; border-radius: var(--radius-xs); font: inherit; }
  button { min-height: 36px; padding: 8px 12px; border: 1px solid #315063; border-radius: var(--radius-xs); background: #102336; color: #e6f3fa; font: inherit; font-size: var(--text-xs); cursor: pointer; }
  .play-controls > button { height: 40px; white-space: nowrap; }
  button:hover:not(:disabled) { border-color: var(--mint, #7ce1c4); background: #173346; }
  button:disabled { opacity: .4; cursor: default; }
  input:focus-visible, select:focus-visible, button:focus-visible, .table-scroll:focus-visible { outline: 2px solid var(--mint, #7ce1c4); outline-offset: 2px; }
  .close-browser { width: 36px; height: 36px; flex: 0 0 36px; padding: 0; font-size: var(--text-xl); }
  .return-cited { color: var(--mint, #7ce1c4); }
  .table-scroll { overflow-x: auto; max-width: 100%; margin-bottom: 10px; }
  .table-scroll table { min-width: 520px; }
  .table-hint { font-size: var(--text-xs); margin: 4px 0; }
  table { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
  th, td { padding: 4px 9px; text-align: left; border-bottom: 1px solid #315063; }
  thead th { color: #94afbf; font-size: var(--text-xs); font-weight: 600; }
  tbody th { font-weight: 600; }
  @media (max-width: 850px) { .play-controls { grid-template-columns: 1fr 1fr; } .play-controls label { grid-column: 1 / -1; } }
  @media (max-width: 480px) { .nba-game-browser { padding: 12px; } .play-controls { gap: 10px; } .play-controls label:first-child { grid-column: 1 / -1; } }
</style>
