<script lang="ts">
  import HelpTip from '../HelpTip.svelte';
  import {SOCCER} from '../glossary';
  import {hint} from '../hint';
  import {fieldLabel} from '../metricFormat';
  import {onDestroy, tick} from 'svelte';
  import {surface} from '@sportsdataverse/sporty';
  import {toSVG} from '@sportsdataverse/sporty/svg';
  import {soccerPitch} from '../surfaceGeometry';
  import ShotGoalView from './ShotGoalView.svelte';
  import ShotMarker from './ShotMarker.svelte';
  import {teamChartPalette} from '../teamPalettes';
  import {eventClock, recapSources, sourceName, staticRecap, type SourceRecord, type RecapEvent} from './soccerRecap';

  export let actions: SourceRecord[] = [];
  export let analytics: SourceRecord[] = [];
  export let total = 0;
  export let matchKey = '';
  export let timeline: SourceRecord[] = [];
  export let focusTimelineKey = '';
  export let focusRevision = 0;
  export let season: number | undefined = undefined;

  const scene = surface('soccer', 'fifa', {updates: soccerPitch, colorUpdates: {plot_background: '#0b211d'}});
  // Only trusted package geometry enters this markup; event data use SVG bindings.
  const geometry = toSVG(scene, {width: 920, arcs: 'svg'}).replace(/^<svg[^>]*>/, '').replace(/<\/svg>$/, '');
  const [x0, y0, x1, y1] = scene.bbox;
  const viewBox = `${x0} ${-y1} ${x1 - x0} ${y1 - y0}`;
  let provider = '';
  let team = 'all';
  let kind = 'all';
  let possession = 'all';
  let selected = 0;
  let playing = false;
  let speed = 1500;
  let timer: ReturnType<typeof setInterval> | undefined;
  let dataKey: unknown;
  let appliedFocus = '';
  let fullPitch = false;
  let detailKey = '';
  let closeDetail: HTMLButtonElement;
  let shotTrigger: SVGGElement;
  let fallbackShotTrigger: HTMLButtonElement;
  let pitchWrap: HTMLDivElement;
  let tooltipKey = '';
  let tooltipX = 12;
  let tooltipY = 12;

  $: resetData(matchKey, actions, analytics, timeline);
  $: sources = recapSources(actions, analytics, timeline);
  $: providers = [...sources.keys()];
  $: source = providers.includes(provider) ? provider : providers[0] ?? '';
  $: events = sources.get(source) ?? [];
  $: teams = [...new Map(events.filter(e => e.team).map(e => [e.team, e.teamName] as const))];
  $: kinds = [...new Set(events.map(e => e.kind))];
  $: possessions = [...new Set(events.map(e => e.possession).filter(Boolean))];
  $: filtered = events.filter(e => (team === 'all' || e.team === team) && (kind === 'all' || e.kind === kind)
    && (possession === 'all' || e.possession === possession));
  $: current = filtered[selected] ?? filtered[0];
  $: playerColors = teamChartPalette(current?.teamName === 'Recorded team' ? '' : current?.teamName ?? '', 'soccer', season, ['#91b4bd', '#183c49']);
  $: if (current?.key !== tooltipKey) tooltipKey = '';
  $: recap = staticRecap(current);
  $: shotEndpoint = current?.shot?.endpoint;
  $: shotEvent = recap.category === 'shot' || recap.category === 'goal';
  // Crop only when every recorded position fits. Long-range shots retain context.
  $: positions = [current?.start, current?.end, shotEndpoint].filter((p): p is {x:number; y:number} => !!p);
  $: third = shotEvent && positions.length ? positions.every(p => p.x >= 70) ? 'right'
    : positions.every(p => p.x <= 35) ? 'left' : '' : recap.zone ? recap.zone.x >= 70 ? 'right' : 'left' : '';
  $: focused = shotEvent && !fullPitch && !!third;
  $: pitchViewBox = focused ? third === 'right' ? '-36 -56 72 40' : '-36 16 72 40' : viewBox;
  $: if (current?.key !== detailKey) detailKey = '';
  $: fotmobShots = sources.get('fotmob') ?? [];
  $: visibleCount = source === 'statsbomb' ? Math.max(total, events.length) : events.length;
  $: if (selected >= filtered.length) {selected = 0; pause();}
  // Keep assignments visible to Svelte's dependency ordering so source and
  // filtered events update together, including the initial timeline selection.
  $: if (focusTimelineKey && appliedFocus !== `${focusTimelineKey}:${focusRevision}`) {
    const index = (sources.get('espn') ?? []).findIndex(event => event.qualifiers.timeline_key === focusTimelineKey);
    if (index >= 0) {
      pause(); provider = 'espn'; team = 'all'; kind = 'all'; possession = 'all'; selected = index;
      appliedFocus = `${focusTimelineKey}:${focusRevision}`;
    }
  }
  $: if (current && selected === filtered.length - 1 && playing) pause();

  function pause() {
    playing = false;
    if (timer !== undefined) clearInterval(timer);
    timer = undefined;
  }
  function resetData(key: string, nextActions: SourceRecord[], nextAnalytics: SourceRecord[], nextTimeline: SourceRecord[]) {
    const next = [key, nextActions, nextAnalytics, nextTimeline];
    if (!next.some((v, i) => !Array.isArray(dataKey) || dataKey[i] !== v)) return;
    dataKey = next;
    pause(); selected = 0; provider = ''; team = 'all'; kind = 'all'; possession = 'all'; appliedFocus = ''; fullPitch = false; detailKey = ''; tooltipKey = '';
  }
  function restartFilters() {pause(); selected = 0;}
  function changeSource() {team = 'all'; kind = 'all'; possession = 'all'; restartFilters();}
  function step(delta: number) {pause(); selected = Math.max(0, Math.min(filtered.length - 1, selected + delta));}
  function toggle() {
    if (playing) {pause(); return;}
    if (filtered.length < 2) return;
    if (selected >= filtered.length - 1) selected = 0;
    playing = true;
    timer = setInterval(() => {
      if (selected >= filtered.length - 1) {pause(); return;}
      selected += 1;
    }, speed);
  }
  function select(index: number) {pause(); selected = index;}
  async function openShot() {
    if (!current?.shot) return;
    tooltipKey = '';
    pause(); detailKey = current.key;
    await tick(); closeDetail?.focus();
  }
  async function returnToPitch() {
    detailKey = '';
    await tick(); (shotEndpoint ? shotTrigger : fallbackShotTrigger)?.focus();
  }
  function showPlayer(event: MouseEvent | FocusEvent | KeyboardEvent) {
    if (!current) return;
    const marker = (event.currentTarget as SVGGElement).getBoundingClientRect();
    const wrap = pitchWrap.getBoundingClientRect();
    tooltipX = Math.max(12, Math.min(marker.left - wrap.left, wrap.width - 244));
    tooltipY = Math.max(12, Math.min(marker.bottom - wrap.top + 10, wrap.height - 120));
    tooltipKey = current.key;
  }
  function arrow(event: RecapEvent) {
    if (!event.start || !event.end) return '';
    const angle = Math.atan2(event.end.y - event.start.y, event.end.x - event.start.x);
    if (event.start.x === event.end.x && event.start.y === event.end.y) return '';
    const a = angle + .45, b = angle - .45;
    const tx = event.end.x - 1.5 * Math.cos(angle), ty = event.end.y - 1.5 * Math.sin(angle);
    return `M${tx - 3 * Math.cos(a)},${ty - 3 * Math.sin(a)} L${tx},${ty} L${tx - 3 * Math.cos(b)},${ty - 3 * Math.sin(b)}Z`;
  }
  onDestroy(pause);
</script>

<section class="pitch-recap" aria-label="Soccer pitch event recap">
  <header><div><small>RECORDED EVENT RECAP</small><h4>On the pitch</h4></div>
    <span class="source">{sourceName(source) || 'No location data'}</span></header>
  {#if providers.length}
    <div class="filters">
      <label>Recap source <select use:hint={'Each source records different events, so they are shown separately.'} value={source} on:change={event => {provider = event.currentTarget.value; changeSource();}}>
        {#each providers as name}<option value={name}>{sourceName(name)}</option>{/each}
      </select></label>
      <label>Recap team <select use:hint={'Show one team’s events.'} bind:value={team} on:change={restartFilters}><option value="all">Both teams</option>
        {#each teams as [id, name]}<option value={id}>{name === 'Recorded team' ? `Team ${id}` : name}</option>{/each}
      </select></label>
      <label>Event type <select use:hint={'Show one type of event, such as shots or passes.'} bind:value={kind} on:change={restartFilters}><option value="all">All recorded types</option>
        {#each kinds as value}<option value={value}>{value}</option>{/each}
      </select></label>
      {#if possessions.length}<label>Possession <select use:hint={'Show one spell of possession, using the source’s own numbering.'} bind:value={possession} on:change={restartFilters}>
        <option value="all">All recorded possessions</option>{#each possessions as value}<option value={value}>{value}</option>{/each}
      </select></label>{/if}
    </div>
    <p class="coverage">{events.length} of {visibleCount} recorded events can be shown · {filtered.length} match the filters.
      {#if visibleCount > events.length}The rest are left out, so this recap is incomplete.{/if}</p>
  {:else}<p class="coverage">This match has no event locations. The timeline is still available.</p>{/if}
  <div class="recap-grid">
    <div class="pitch-wrap" bind:this={pitchWrap}>
      {#if current?.start || recap.zone}
      <div class="view-toolbar">
        <span>{detailKey ? 'Shot detail' : focused ? 'Final third · vertical view' : 'Full pitch'}</span>
        {#if shotEvent && third && !detailKey}<button type="button" use:hint={fullPitch ? 'Zoom in on the end of the pitch where the shot was taken.' : 'Zoom out to the whole pitch.'} on:click={() => fullPitch = !fullPitch}>{fullPitch ? 'Focus on shot' : 'Show full pitch'}</button>{/if}
      </div>
      {#if detailKey && current?.shot}
        <section class="shot-detail" aria-label="Selected shot detail">
          <button type="button" bind:this={closeDetail} use:hint={'Close the goal view.'} on:click={returnToPitch}>← Back to pitch</button>
          <ShotGoalView shot={current.shot}/>
          <p class="coverage">Shows where the shot was heading, not the path of the ball.</p>
        </section>
      {:else}
      {#key `${current?.key}:${focused}`}
      <svg viewBox={pitchViewBox} class:playing class:focused class="event-pitch" role="group" aria-label="Recorded action start and end locations">
        <g transform={focused ? 'rotate(-90)' : undefined}>
        {@html geometry}
        <g transform="translate(-52.5,-34)">
          {#if current?.start && shotEndpoint}
            <line class="shot-path" x1={current.start.x} y1={current.start.y} x2={shotEndpoint.x} y2={shotEndpoint.y}/>
            <g class="shot-trigger" role="button" tabindex="0" aria-label="Open shot detail" bind:this={shotTrigger}
              on:click={openShot} on:keydown={event => {if (event.key === 'Enter' || event.key === ' ') {event.preventDefault(); openShot();}}}>
              <ShotMarker x={shotEndpoint.x} y={shotEndpoint.y} size={2} outcome={current.shot?.outcome}/>
              <circle cx={shotEndpoint.x} cy={shotEndpoint.y} r="2.2" fill="transparent"/>
            </g>
          {/if}
          {#if !current?.start && recap.zone}
            <rect class="commentary-zone" x={recap.zone.x} y={recap.zone.y} width={recap.zone.width} height={recap.zone.height}/>
          {/if}
          {#if current?.start}
            {#if current.end}
              <line class="action-path" x1={current.start.x} y1={current.start.y} x2={current.end.x} y2={current.end.y}/>
              <path class="arrow" d={arrow(current)}/>
              <circle class="endpoint" cx={current.end.x} cy={current.end.y} r="1.2"/>
            {/if}
            <g class="player-marker" role="button" tabindex="0" aria-label={`Player details: ${current.player}`}
              aria-expanded={tooltipKey === current.key} aria-describedby={tooltipKey === current.key ? 'recap-player-tooltip' : undefined}
              on:mouseenter={showPlayer} on:mouseleave={() => tooltipKey = ''} on:focus={showPlayer} on:blur={() => tooltipKey = ''}
              on:click={showPlayer} on:keydown={event => {if (event.key === 'Escape') tooltipKey = ''; else if (event.key === 'Enter' || event.key === ' ') {event.preventDefault(); showPlayer(event);}}}>
              <circle class="halo" cx={current.start.x} cy={current.start.y} r="1.7" style={`stroke:${playerColors[1]}`}/>
              <circle class="event-point" cx={current.start.x} cy={current.start.y} r="1.1" style={`fill:${playerColors[0]}`}/>
              <circle cx={current.start.x} cy={current.start.y} r=".82" fill="none" stroke={playerColors[1]} stroke-width=".2"/>
              {#if current.number}<text class="shirt-number" transform={`translate(${current.start.x},${current.start.y})${focused ? ' rotate(90)' : ''}`}
                text-anchor="middle" dominant-baseline="central">{current.number}</text>{/if}
              <circle cx={current.start.x} cy={current.start.y} r="2" fill="transparent"/>
            </g>
          {/if}
        </g>
        </g>
      </svg>
      {/key}
      {/if}
      {#if current && tooltipKey === current.key && !detailKey}
        <div class="player-tooltip" id="recap-player-tooltip" role="tooltip" style={`left:${tooltipX}px;top:${tooltipY}px;border-color:${playerColors[0]}`}>
          <strong>{current.player}</strong><span>{current.teamName}</span>
          <span>{current.number ? `#${current.number}` : 'Number not recorded'} · {current.position || 'Position not recorded'}</span>
        </div>
      {/if}
      {#if !current?.start && recap.zone}<p class="location-gap">From commentary: {recap.zone.label}. Shaded area is a broad zone, not an exact position.</p>{/if}
      {:else if current}
        <div class="static-event" class:discipline={recap.category === 'card'} aria-label="Event summary visual">
          <span class="event-icon" aria-hidden="true">{recap.category === 'substitution' ? '⇄' : recap.category === 'card' ? '▮' : recap.category === 'goal' || recap.category === 'shot' ? '⚽' : '◷'}</span>
          <strong>{current.kind}</strong><span>{eventClock(current)} · {current.teamName}</span>
          {#if recap.category === 'substitution'}
            <div class="replacement"><span>↑ ON<br/><strong>{String(current.qualifiers.player_in || 'Not recorded')}</strong></span>
              <span>↓ OFF<br/><strong>{String(current.qualifiers.player_out || 'Not recorded')}</strong></span></div>
          {:else}<strong>{current.player === 'Not recorded' ? 'Player not recorded' : current.player}</strong>{/if}
          {#if recap.assist}<span>Assist · {recap.assist}</span>{/if}
          <small>No spatial location was recorded for this event.</small>
        </div>
      {/if}
      {#if current?.provider === 'espn' && !current.start && !recap.zone}<p class="location-gap">The selected timeline event has no recorded pitch coordinates.</p>{/if}
      {#if source === 'espn' && !current?.shot && fotmobShots.length && (recap.category === 'goal' || recap.category === 'shot')}
        <p class="location-gap">FotMob has {fotmobShots.length} shots for this match, but none could be matched to this event with certainty.</p>
        <button type="button" use:hint={'Switch the source to FotMob to look through its shots.'} on:click={() => {provider = 'fotmob'; changeSource();}}>Browse recorded FotMob shots</button>
      {/if}
      {#if focusTimelineKey && source !== 'espn'}<p class="coverage">You are looking at another source’s events. Select a timeline event to go back.</p>{/if}
      {#if current?.qualifiers.spatial_provider}<p class="coverage">Spatial context: {sourceName(String(current.qualifiers.spatial_provider))} · matched event {String(current.qualifiers.spatial_event_id)}.</p>{/if}
      {#if current?.shot}
        <p class="shot-caption"><strong>{current.shot.outcome === 'saved' ? 'Saved' : current.shot.outcome === 'blocked' ? 'Blocked' : current.shot.outcome === 'goal' ? 'Goal' : 'Missed / other shot'}</strong>
          · The dot is where the shot was taken. The dashed line joins it to where the shot ended, not the ball’s real path.</p>
        {#if !shotEndpoint && (current.shot.outcome === 'blocked' || current.shot.outcome === 'saved')}
          <p class="location-gap">The {current.shot.outcome === 'blocked' ? 'block' : 'save'} location was not recorded.</p>
        {/if}
        {#if !detailKey}
          {#if !shotEndpoint}<button type="button" class="ball-detail-fallback" bind:this={fallbackShotTrigger} use:hint={'See where the shot was heading, from in front of the goal.'} on:click={openShot} aria-label="Open shot detail">
            <svg viewBox="0 0 24 24" aria-hidden="true"><ShotMarker x={12} y={12} size={22} outcome={current.shot.outcome}/></svg>View shot detail</button>{/if}
          <p class="coverage">Select the ball for the goal view, or point at the player for their name.</p>
        {/if}
      {:else if current?.start && !current.end}<p class="location-gap">Only the starting point was recorded for this event.</p>{/if}
      {#if !focusTimelineKey || source !== 'espn'}
      <div class="transport" aria-label="Recap playback controls">
        <button type="button" aria-label="Previous action" use:hint={'Previous event'} disabled={!current || selected <= 0} on:click={() => step(-1)}>← Previous</button>
        {#if !focusTimelineKey}<button type="button" class="play" use:hint={'Step through the events in order, one at a time.'} disabled={filtered.length < 2} aria-pressed={playing} on:click={toggle}>
          {playing ? 'Pause recap' : 'Play recap'}</button>
        {/if}
        <button type="button" aria-label="Next action" use:hint={'Next event'} disabled={!current || selected >= filtered.length - 1} on:click={() => step(1)}>Next →</button>
        {#if !focusTimelineKey}<label>Playback pace <select use:hint={'How long each event stays on screen.'} bind:value={speed} on:change={pause}>
          <option value={3000}>Slow</option><option value={1500}>Normal</option><option value={750}>Fast</option>
        </select></label>{/if}
      </div>
            {/if}
    </div>
    <div class="event-context">
      {#if current}
        <div class="event-title"><span>{eventClock(current)}</span><span>{selected + 1} / {filtered.length}</span></div>
        <h5>{current.kind} · {current.player}</h5>
        {#if current.qualifiers.text}<p>{String(current.qualifiers.text)}</p>{/if}
        <p>{current.period === null ? 'Period not recorded' : `Period ${current.period}`} · {current.teamName === 'Recorded team' ? `Team ${current.team || 'not recorded'}` : current.teamName}</p>
        {#if current.uncertainOrder}<p class="gap">Several events share this time, so their exact order is not certain.</p>{/if}
        <dl><div><dt>Outcome</dt><dd>{current.outcome}</dd></div>
          {#if !focusTimelineKey || current.xg !== null}<div><dt><HelpTip term label="Shot xG" text={SOCCER.xg}/></dt><dd>{current.xg === null ? 'Not recorded' : current.xg.toFixed(3)}</dd></div>{/if}
          {#if !focusTimelineKey || current.xgot !== null}<div><dt><HelpTip term label="xGOT" text={SOCCER.xgot}/></dt><dd>{current.xgot === null ? 'Not recorded' : current.xgot.toFixed(3)}</dd></div>{/if}
          {#if !focusTimelineKey || current.xt !== null}<div><dt><HelpTip term label="xT added" text={SOCCER.xt}/></dt><dd>{current.xt === null ? 'Not recorded' : current.xt.toFixed(3)}</dd></div>{/if}
          {#if !focusTimelineKey || current.possession}<div><dt><HelpTip term label="Possession" text={SOCCER.possession}/></dt><dd>{current.possession || 'Not recorded'}</dd></div>{/if}
          {#each ['player_in', 'player_out', 'play_pattern', 'body_part', 'technique', 'under_pressure', 'pass_recipient_name', 'situation', 'shot_type', 'duel_type'] as field}
            {#if current.qualifiers[field] != null}<div><dt>{fieldLabel(field)}</dt><dd>{String(current.qualifiers[field])}</dd></div>{/if}
          {/each}
        </dl>
        <small>{current.orientation} Player identity: {sourceName(source)}{current.shot ? `; shot data: ${sourceName(current.shot.provider)}` : ''}.</small>
        <p class="source-id">Source event: {current.id.startsWith('unidentified-') ? 'ID not recorded' : current.id}</p>
      {:else}<p>No recorded events match this selection.</p>{/if}
    </div>
  </div>
  {#if filtered.length && (!focusTimelineKey || source !== 'espn')}
    <label class="event-picker">Recorded action <select use:hint={'Jump to an event.'} value={selected} on:change={event => select(Number(event.currentTarget.value))}>
      {#each filtered as event, index}<option value={index}>{eventClock(event)} · {event.kind} · {event.player}</option>{/each}
    </select></label>
    <input class="scrubber" use:hint={'Drag to move through the events.'} type="range" min="0" max={Math.max(0, filtered.length - 1)} value={selected}
      aria-label="Recap event position" aria-valuetext={current ? `${eventClock(current)} ${current.kind}` : ''}
      on:input={event => select(Number(event.currentTarget.value))}/>
  {/if}
  <footer>Each line joins the recorded start and end of one event. The ball's real path and the other players' positions are not recorded.</footer>
</section>

<style>
  .pitch-recap {margin:18px 0;border:1px solid #315063;border-radius:var(--radius-lg);background:#0c202c;overflow:hidden;color:#e6f3fa;}
  header,.filters,.coverage,.event-picker,footer {padding:16px 20px;}header {display:flex;justify-content:space-between;align-items:center;gap:12px;border-bottom:1px solid #315063;}
  h4 {margin:4px 0 0;font-size:var(--text-xl);}small,dt,.coverage,footer,.source-id {color:#a7becd;line-height:1.5;}header small {color:#80e7d1;letter-spacing:.12em;font-size:.65rem;}
  .source {border:1px solid #426376;border-radius:var(--radius-pill);padding:5px 12px;font-size:var(--text-sm);}.filters {display:flex;gap:12px;flex-wrap:wrap;padding-bottom:0;}
  label {display:flex;flex-direction:column;gap:6px;min-width:0;font-size:var(--text-sm);}button,select {border:1px solid #426376;background:#102c3b;color:#e6f3fa;border-radius:var(--radius-sm);padding:9px;max-width:100%;}
  button {cursor:pointer;}button:disabled {opacity:.4;cursor:default;}button:focus-visible,select:focus-visible,input:focus-visible {outline:2px solid #80e7d1;outline-offset:3px;}
  .play {border-color:#80e7d1;color:#80e7d1;}.coverage {margin:0;font-size:var(--text-sm);}.recap-grid {display:grid;grid-template-columns:minmax(0,1.8fr) minmax(240px,1fr);border-top:1px solid #315063;}
  .pitch-wrap {position:relative;padding:12px;min-width:0;}svg {display:block;width:100%;background:#0b211d;border-radius:var(--radius-md);}.transport {display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:12px 0;}
  .static-event {min-height:260px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px;padding:24px;text-align:center;background:radial-gradient(ellipse at top,#1c4a3d,#0b211d);border-radius:var(--radius-md);}
  .event-icon {font-size:3rem;color:#91f2d5;}.discipline .event-icon {color:#ffc680;}.replacement {display:grid;grid-template-columns:1fr 1fr;gap:28px;line-height:1.8;}
  svg .commentary-zone {fill:#ffc680;fill-opacity:.25;stroke:#ffc680;stroke-width:.5;stroke-dasharray:2 1;}
  .transport label {margin-left:auto;}svg .action-path,svg .arrow {fill:none;stroke:#91f2d5;stroke-width:.8;}svg .endpoint {fill:#ffc680;stroke:#071e22;stroke-width:.6;}
  svg .arrow {fill:#91f2d5;stroke-width:.3;}
  svg .shot-path {stroke:#ffd188;stroke-width:.65;stroke-dasharray:2 1.5;}
  .shot-caption {font-size:var(--text-sm);color:#bcd2cd;line-height:1.5;}
  .view-toolbar {display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:42px;margin-bottom:8px;font-size:var(--text-sm);color:#a7becd;}
  .event-pitch,.shot-detail {animation:reveal-event .35s ease-out;}
  .event-pitch.focused {max-height:440px;}
  .shot-detail {min-height:240px;padding:16px;background:#0b211d;border-radius:var(--radius-md);}
  .shot-trigger {cursor:pointer;}.shot-trigger:focus-visible circle {stroke:white;stroke-width:.7;stroke-dasharray:1 1;}
  .player-marker {cursor:help;}.player-marker:focus-visible .halo {stroke:white;opacity:1;}
  .shirt-number {fill:white;stroke:#071e22;stroke-width:.12;paint-order:stroke;font-size:1.05px;font-weight:800;pointer-events:none;}
  .player-tooltip {position:absolute;z-index:3;display:grid;gap:5px;width:208px;max-width:calc(100% - 48px);padding:10px 12px;border:1px solid;background:#091c29;border-radius:var(--radius-md);box-shadow:0 6px 20px #0008;font-size:var(--text-sm);pointer-events:none;}
  .player-tooltip span {color:#c0d3df;}.ball-detail-fallback {display:flex;align-items:center;gap:8px;}.ball-detail-fallback svg {width:24px;background:transparent;}
  @keyframes reveal-event {from {opacity:0;transform:translateY(8px);}to {opacity:1;transform:translateY(0);}}
  @media(prefers-reduced-motion:reduce) {.event-pitch,.shot-detail {animation:none;}}
  svg .event-point {stroke:white;stroke-width:.22;}svg .halo {fill:none;stroke-width:.2;opacity:.65;}
  svg.playing .halo {animation:recap-focus 1s ease-in-out infinite;}@keyframes recap-focus {50% {opacity:1;stroke-width:1;}}
  @media(prefers-reduced-motion:reduce) {svg.playing .halo {animation:none;}}
  .event-context {padding:18px;border-left:1px solid #315063;min-width:0;}.event-title {display:flex;justify-content:space-between;gap:10px;color:#91f2d5;font-size:var(--text-sm);}
  h5 {font-size:var(--text-base);margin:14px 0 8px;}.event-context p {font-size:var(--text-sm);line-height:1.5;}.gap,.location-gap {color:#ffc680;font-size:var(--text-sm);}
  dl {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:14px 0;}dt {font-size:var(--text-2xs);}dd {margin:4px 0 0;overflow-wrap:anywhere;}
  .event-picker {padding-bottom:8px;}.scrubber {display:block;width:calc(100% - 40px);margin:4px 20px 18px;accent-color:#80e7d1;}footer {border-top:1px solid #315063;font-size:var(--text-xs);}
  @media(max-width:760px) {.recap-grid {grid-template-columns:minmax(0,1fr);}.event-context {border-left:0;border-top:1px solid #315063;}header,.filters,.coverage,.event-picker,footer {padding-left:12px;padding-right:12px;}.filters label {flex:1 1 120px;}.transport label {margin-left:0;}.source {font-size:var(--text-2xs);}}
</style>
