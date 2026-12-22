<script lang="ts">
  import HelpTip from '../HelpTip.svelte';
  import {BASKETBALL} from '../glossary';
  import {hint} from '../hint';
  import {onDestroy} from 'svelte';
  import type {Evidence} from '../types';
  import {halfCourt} from '../surfaceGeometry';
  import {teamChartDisplayPalette} from '../teamPalettes';
  import {elapsedSeconds, gameShots, leadChanges, marginTimeline, periodLabel as leaguePeriodLabel, periodLength as leaguePeriodLength,
    periodStart as leaguePeriodStart, regulationPeriods, timeouts, foulMoments, teamCode, type RecapShot} from './nbaRecap';

  export let plays: Evidence[] = [];
  export let citedId: number | undefined = undefined;
  export let home = 'Home';
  export let away = 'Away';
  export let season: number | undefined = undefined;
  export let onopen: (playId: number) => void = () => undefined;

  const width = 640, height = 180, left = 40, right = 12, top = 16, bottom = 28;
  let quarter = 'all';
  let team = 'all';
  let player = 'all';
  let selected = 0;
  let playing = false;
  let speed = 1500;
  let timer: ReturnType<typeof setInterval> | undefined;
  let dataKey: unknown;

  $: resetData(plays);
  $: sport = plays[0]?.visualization?.sport ?? 'nba';
  $: court = halfCourt(sport);
  $: periodLabel = (period: number) => leaguePeriodLabel(period, sport);
  $: periodLength = (period: number) => leaguePeriodLength(period, sport);
  $: periodStart = (period: number) => leaguePeriodStart(period, sport);
  $: points = marginTimeline(plays);
  $: changes = leadChanges(points);
  $: stoppages = timeouts(plays);
  $: moments = foulMoments(plays);
  $: label = (code: string) => teamCode(plays[0], code);
  $: lastPeriod = Math.max(regulationPeriods(sport), ...plays.map(play => play.visualization?.period ?? 0));
  $: totalSeconds = periodStart(lastPeriod) + periodLength(lastPeriod);
  $: maxMargin = Math.max(5, ...points.map(point => Math.abs(point.margin)));
  $: periods = Array.from({length: lastPeriod}, (_, index) => index + 1);
  $: path = points.map((point, index) => `${index ? `H${x(point.elapsed)} V` : `M${x(point.elapsed)} `}${y(point.margin)}`).join(' ');
  $: citedPlay = plays.find(play => play.play_id === citedId);
  $: citedElapsed = citedPlay ? elapsedSeconds(citedPlay) : null;
  $: shots = gameShots(plays);
  $: shotPeriods = [...new Set(shots.map(shot => shot.period))].sort((a, b) => a - b);
  $: teams = [...new Set(shots.map(shot => shot.team).filter(Boolean))];
  $: players = [...new Set(shots.filter(shot => team === 'all' || shot.team === team).map(shot => shot.player))].sort();
  $: matching = shots.filter(shot => (quarter === 'all' || String(shot.period) === quarter) && (team === 'all' || shot.team === team)
    && (player === 'all' || shot.player === player));
  $: located = matching.filter((shot): shot is RecapShot & {x: number; y: number} => shot.x != null && shot.y != null);
  $: unlocated = matching.length - located.length;
  $: if (selected >= located.length) {selected = 0; pause();}
  $: current = located[selected];
  $: if (current && selected === located.length - 1 && playing) pause();
  $: homePalette = teamChartDisplayPalette(home, sport, season);
  $: awayPalette = teamChartDisplayPalette(away, sport, season);

  function x(elapsed: number) { return left + (elapsed / totalSeconds) * (width - left - right); }
  function y(margin: number) { return top + (1 - (margin + maxMargin) / (2 * maxMargin)) * (height - top - bottom); }
  function color(code: string) { return (code === home ? homePalette : code === away ? awayPalette : ['#91b4bd', '#183c49'])[0]; }
  function leader(margin: number) { return margin === 0 ? 'Tied' : `${label(margin > 0 ? home : away)} +${Math.abs(margin)}`; }
  function resetData(next: Evidence[]) {
    if (dataKey === next) return;
    dataKey = next;
    pause(); selected = 0; quarter = 'all'; team = 'all'; player = 'all';
  }
  function pause() {
    playing = false;
    if (timer !== undefined) clearInterval(timer);
    timer = undefined;
  }
  function restartFilters() { pause(); selected = 0; }
  function step(delta: number) { pause(); selected = Math.max(0, Math.min(located.length - 1, selected + delta)); }
  function select(index: number) { pause(); selected = index; }
  function toggle() {
    if (playing) { pause(); return; }
    if (located.length < 2) return;
    if (selected >= located.length - 1) selected = 0;
    playing = true;
    timer = setInterval(() => {
      if (selected >= located.length - 1) { pause(); return; }
      selected += 1;
    }, speed);
  }
  onDestroy(pause);
</script>

<section class="nba-recap" aria-label="Game recap">
  <header><div><small>RECORDED GAME RECAP</small><h4>Score margin and shots</h4></div></header>
  <div class="timeline">
    <h5>Score margin by {sport === 'nba' ? 'quarter' : 'half'}</h5>
    {#if points.length}
      <p class="coverage">{points.length} events with a recorded score and clock · {changes.length} lead change{changes.length === 1 ? '' : 's'} ·
        {stoppages.length} recorded timeout{stoppages.length === 1 ? '' : 's'}. Select a lead change to open that play.</p>
      <svg viewBox={`0 0 ${width} ${height}`} role="group" aria-label={`Score margin timeline: ${label(home)} above the line, ${label(away)} below`}>
        {#each periods as period}
          <line class="period" x1={x(periodStart(period))} x2={x(periodStart(period))} y1={top} y2={height - bottom}/>
          <text class="axis" x={x(periodStart(period) + periodLength(period) / 2)} y={height - 8}>{periodLabel(period)}</text>
        {/each}
        <line class="zero" x1={left} x2={width - right} y1={y(0)} y2={y(0)}/>
        <text class="axis side" x="4" y={top + 8}>{label(home)} +{maxMargin}</text>
        <text class="axis side" x="4" y={height - bottom}>{label(away)} +{maxMargin}</text>
        <path class="margin" d={path}/>
        {#each stoppages as stoppage}
          <path class="timeout" d={`M${x(stoppage.elapsed)} ${height - bottom} l-3 6 h6 z`} style={`fill:${color(stoppage.team)}`}>
            <title>{stoppage.description}</title></path>
        {/each}
        {#each moments as moment}
          <g class={`foul-moment ${moment.kind}`} role="button" tabindex="0" transform={`translate(${x(moment.elapsed)} ${top - 6})`}
            aria-label={`${moment.label}. Open event ${moment.playId}`} style={`--moment-color:${color(moment.team)}`}
            on:click={() => onopen(moment.playId)} on:keydown={event => {if (event.key === 'Enter' || event.key === ' ') {event.preventDefault(); onopen(moment.playId);}}}>
            {#if moment.kind === 'foul_out'}<path d="M-3 -3 L3 3 M3 -3 L-3 3"/>{:else}<circle r={moment.kind === 'double_bonus' ? 3.4 : 2.6}/>{/if}
            <title>{moment.label}</title>
          </g>
        {/each}
        {#if citedElapsed != null}
          <line class="cited" x1={x(citedElapsed)} x2={x(citedElapsed)} y1={top} y2={height - bottom}/>
          <text class="cited-label" x={x(citedElapsed) + 3} y={top + 2}>In the report</text>
        {/if}
        {#each changes as change}
          <g class="lead-change" role="button" tabindex="0" transform={`translate(${x(change.elapsed)} ${y(change.margin)})`}
            aria-label={`Lead change ${periodLabel(change.period)} ${change.clock}: ${leader(change.margin)}. Open event ${change.playId}`}
            on:click={() => onopen(change.playId)} on:keydown={event => {if (event.key === 'Enter' || event.key === ' ') {event.preventDefault(); onopen(change.playId);}}}>
            <path d="M0 -4 L4 0 L0 4 L-4 0 Z"/><title>Lead change · {periodLabel(change.period)} {change.clock} · {leader(change.margin)}</title>
          </g>
        {/each}
      </svg>
      <p class="legend"><span class="key line"></span>Recorded margin <span class="key diamond"></span>Lead change
        <span class="key triangle"></span>Timeout <span class="key cited-key"></span>Event used in the report
        {#if moments.length}<span class="key bonus-key"></span><HelpTip term label="Reached 1-and-1 / double bonus (larger)" text={BASKETBALL.bonus}/> <span class="key foul-out-key">×</span>Foul-out{/if}</p>
    {:else}<p class="coverage">No events with a recorded score and clock are available, so no margin timeline is drawn.</p>{/if}
  </div>
  <div class="shots">
    <h5>Shot chart · field-goal attempts</h5>
    <div class="filters">
      <label>Shot {sport === 'nba' ? 'quarter' : 'period'} <select use:hint={'Show shots from one part of the game.'} bind:value={quarter} on:change={restartFilters}><option value="all">All {sport === 'nba' ? 'quarters' : 'periods'}</option>
        {#each shotPeriods as period}<option value={String(period)}>{periodLabel(period)}</option>{/each}</select></label>
      <label>Shot team <select use:hint={'Show one team’s shots.'} bind:value={team} on:change={() => {player = 'all'; restartFilters();}}><option value="all">Both teams</option>
        {#each teams as code}<option value={code}>{label(code)}</option>{/each}</select></label>
      <label>Shot player <select use:hint={'Show one player’s shots.'} bind:value={player} on:change={restartFilters}><option value="all">All players</option>
        {#each players as name}<option value={name}>{name}</option>{/each}</select></label>
    </div>
    <p class="coverage">{located.length} of {matching.length} field-goal attempts have recorded coordinates.
      {#if unlocated}{unlocated} without recorded coordinates {unlocated === 1 ? 'is' : 'are'} not plotted; no location is estimated.{/if}
      Free throws are excluded.</p>
    <div class="shot-grid">
      <svg class="court" viewBox="0 0 50 47" role="group" aria-label="Half court with every recorded shot location for the selected filters">
        <rect class="floor" x=".5" y=".5" width="49" height="46" rx=".8"/>
        <rect x={court.laneX} y="0" width={court.laneWidth} height={court.laneLength}/>
        <circle cx="25" cy={court.laneLength} r={court.freeThrowRadius}/>
        <path d={`M${court.cornerLeft} ${court.arcY} A${court.arcRadius} ${court.arcRadius} 0 0 0 ${court.cornerRight} ${court.arcY}`}/>
        <path d={`M${court.cornerLeft} 0 L${court.cornerLeft} ${court.arcY} M${court.cornerRight} 0 L${court.cornerRight} ${court.arcY}`}/>
        <line x1="22" x2="28" y1="4" y2="4"/>
        <circle cx="25" cy={court.basketY} r={court.rimRadius}/>
        {#each located as shot, index}
          <g class="shot" class:made={shot.made} class:current={index === selected} transform={`translate(${shot.x} ${shot.y})`}
            role="button" tabindex="-1" aria-label={`${shot.made ? 'Made' : 'Missed'} shot by ${shot.player}, ${periodLabel(shot.period)} ${shot.clock}`}
            on:click={() => select(index)} on:keydown={event => {if (event.key === 'Enter' || event.key === ' ') {event.preventDefault(); select(index);}}}>
            {#if shot.made}<circle r=".75" style={`fill:${color(shot.team)}`}/>
            {:else}<path d="M-.6 -.6 L.6 .6 M.6 -.6 L-.6 .6" style={`stroke:${color(shot.team)}`}/>{/if}
            {#if index === selected}<circle class="ring" r="1.3"/>{/if}
          </g>
        {/each}
      </svg>
      <div class="shot-detail" aria-live="polite">
        {#if current}
          <div class="shot-title"><span>{periodLabel(current.period)} {current.clock}</span><span>{selected + 1} / {located.length}</span></div>
          <h6>{current.player} · {label(current.team)}</h6>
          <p>{current.description}</p>
          <dl><div><dt>Result</dt><dd>{current.made ? 'Made' : 'Missed'}</dd></div>
            <div><dt>Points if made</dt><dd>{current.value ?? 'Not recorded'}</dd></div>
            <div><dt>Distance</dt><dd>{current.distance != null ? `${current.distance} ft` : 'Not recorded'}</dd></div>
            <div><dt>Event</dt><dd>#{current.playId}{current.playId === citedId ? ' · used in the report' : ''}</dd></div></dl>
          <button type="button" use:hint={'Show the full details of this shot below.'} on:click={() => onopen(current.playId)}>Open event details</button>
        {:else}<p>No recorded shot locations match these filters.</p>{/if}
      </div>
    </div>
    <div class="transport" aria-label="Shot playback controls">
      <button type="button" aria-label="Previous shot" use:hint={'Previous shot'} disabled={!current || selected <= 0} on:click={() => step(-1)}>← Previous</button>
      <button type="button" class="play" use:hint={'Step through the shots in order, one at a time.'} disabled={located.length < 2} aria-pressed={playing} on:click={toggle}>{playing ? 'Pause shots' : 'Play shots'}</button>
      <button type="button" aria-label="Next shot" use:hint={'Next shot'} disabled={!current || selected >= located.length - 1} on:click={() => step(1)}>Next →</button>
      <label>Playback pace <select use:hint={'How long each shot stays on screen.'} bind:value={speed} on:change={pause}>
        <option value={3000}>Slow</option><option value={1500}>Normal</option><option value={750}>Fast</option></select></label>
    </div>
    {#if located.length}
      <label class="shot-picker">Recorded shot <select use:hint={'Jump to a shot.'} value={selected} on:change={event => select(Number(event.currentTarget.value))}>
        {#each located as shot, index}<option value={index}>{periodLabel(shot.period)} {shot.clock} · {shot.player} · {shot.made ? 'made' : 'missed'}</option>{/each}
      </select></label>
    {/if}
    <small>Both teams' shots are drawn toward the same basket.</small>
  </div>
</section>

<style>
  .nba-recap {margin:10px 0;border:1px solid #315063;border-radius:var(--radius-lg);background:#0c202c;overflow:hidden;color:#e6f3fa;}
  header {display:flex;justify-content:space-between;align-items:center;gap:12px;padding:8px 16px;border-bottom:1px solid #315063;}
  header small {color:#80e7d1;letter-spacing:.12em;font-size:.65rem;}
  h4 {margin:0;font-size:var(--text-lg);} h5 {margin:0 0 8px;font-size:var(--text-base);} h6 {margin:10px 0 6px;font-size:var(--text-sm);}
  .timeline,.shots {padding:10px 16px;min-width:0;} .shots {border-top:1px solid #315063;}
  small,dt,.coverage,.legend {color:#a7becd;line-height:1.5;} .coverage,.legend {margin:0 0 10px;font-size:var(--text-sm);}
  svg {display:block;width:100%;background:#0b1d28;border-radius:var(--radius-md);}
  .period {stroke:#315063;stroke-width:1;} .zero {stroke:#6f8ea0;stroke-dasharray:4 3;}
  .axis {fill:#a7becd;font-size:10px;text-anchor:middle;} .side {text-anchor:start;font-size:9px;}
  .margin {fill:none;stroke:#91f2d5;stroke-width:1.8;}
  .cited {stroke:#80e7d1;stroke-width:1.5;stroke-dasharray:3 2;} .cited-label {fill:#80e7d1;font-size:9px;dominant-baseline:hanging;}
  .lead-change {cursor:pointer;} .lead-change path {fill:#ffc680;stroke:#0b1d28;stroke-width:1;}
  .lead-change:focus-visible path,.lead-change:hover path {stroke:#fff;stroke-width:1.5;}
  .timeout {stroke:#0b1d28;stroke-width:.6;}
  .legend {display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;}
  .key {display:inline-block;width:12px;height:12px;margin-right:-4px;} .key.line {height:2px;background:#91f2d5;}
  .key.diamond {width:8px;height:8px;background:#ffc680;transform:rotate(45deg);} .key.triangle {width:0;height:0;border:6px solid transparent;border-bottom-color:#a7becd;border-top:0;}
  .key.cited-key {width:2px;background:#80e7d1;}
  .key.bonus-key {width:8px;height:8px;border-radius:50%;background:#c7d6e0;} .key.foul-out-key {width:auto;height:auto;color:#ff9b8a;font-weight:700;}
  .foul-moment {cursor:pointer;} .foul-moment circle {fill:var(--moment-color);stroke:#071521;stroke-width:1;}
  .foul-moment path {stroke:#ff9b8a;stroke-width:1.6;} .foul-moment:focus-visible circle,.foul-moment:focus-visible path {stroke:#fff;}
  .filters {display:flex;gap:12px;flex-wrap:wrap;margin-bottom:10px;}
  label {display:flex;flex-direction:column;gap:6px;min-width:0;font-size:var(--text-sm);}
  button,select {border:1px solid #426376;background:#102c3b;color:#e6f3fa;border-radius:var(--radius-sm);padding:9px;max-width:100%;font:inherit;font-size:var(--text-sm);}
  button {cursor:pointer;} button:disabled {opacity:.4;cursor:default;}
  button:focus-visible,select:focus-visible,.shot:focus-visible {outline:2px solid #80e7d1;outline-offset:3px;}
  .play {border-color:#80e7d1;color:#80e7d1;}
  .shot-grid {display:grid;grid-template-columns:minmax(0,1.4fr) minmax(220px,1fr);gap:16px;}
  .court {max-height:430px;background:#d7a765;} .court rect,.court line,.court > circle,.court > path {fill:none;stroke:#fff7e5;stroke-width:.3;}
  .court .floor {fill:#c99a5b;}
  .shot {cursor:pointer;} .shot circle {stroke:#fff;stroke-width:.15;} .shot path {stroke-width:.35;fill:none;}
  .shot .ring {fill:none;stroke:#fff;stroke-width:.3;}
  .shot-detail {padding:14px;border:1px solid #315063;border-radius:var(--radius-md);min-width:0;}
  .shot-title {display:flex;justify-content:space-between;gap:10px;color:#91f2d5;font-size:var(--text-sm);}
  .shot-detail p {font-size:var(--text-sm);line-height:1.5;color:#c0d3df;}
  dl {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:12px 0;} dt {font-size:var(--text-2xs);} dd {margin:4px 0 0;}
  .transport {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:12px 0;} .transport label {margin-left:auto;}
  .shot-picker {margin-bottom:8px;}
  @media(min-width:1400px) {.nba-recap {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));}.nba-recap > :global(:not(.timeline):not(.shots)) {grid-column:1/-1;}.shots {border-top:0;border-left:1px solid #315063;}}
  @media(max-width:760px) {.shot-grid {grid-template-columns:minmax(0,1fr);}.timeline,.shots,header {padding-left:12px;padding-right:12px;}.transport label {margin-left:0;}}
</style>
