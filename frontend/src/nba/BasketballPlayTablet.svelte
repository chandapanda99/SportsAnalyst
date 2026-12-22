<script lang="ts">
    import HelpTip from '../HelpTip.svelte';
    import {BASKETBALL} from '../glossary';
    import {hint} from '../hint';
    import {gameLabel} from '../reportText';
    import type {Evidence} from '../types';
    import PlayerPortrait from '../PlayerPortrait.svelte';
    import {halfCourt, nbaCenterToTablet} from '../surfaceGeometry';
    import SchematicViewport from '../SchematicViewport.svelte';
    import {colorContrastRatio, teamChartDisplayPalette, teamChartPalette, teamLogoUrl} from '../teamPalettes';
    import {bonusLabel, periodLabel, teamCode} from './nbaRecap';

    export let play: Evidence;
    export let onclose: () => void;
    let selectedLabel = '';
    $: if (play.evidence_id) selectedLabel = '';
    function playerLabel(player: ReturnType<typeof lineupMarkers>[number]) {
        return `${player.team} · ${player.name ?? `player ${player.id}`}${player.position ? ` · ${player.position}` : ''} · reconstructed lineup position, not a recorded tracking location`;
    }

    $: visualization = play.visualization;
    // College games draw the NCAA court (shorter arc, 12-foot lane); colors and labels follow the league.
    $: sport = visualization?.sport ?? 'nba';
    $: court = halfCourt(sport);
    $: shot = courtPoint(visualization?.shot_x, visualization?.shot_y, visualization?.shot_coordinate_system);
    $: shotDistance = visualization?.shot_distance ?? describedDistance(play.description ?? '');
    $: madeShot = visualization?.shot_result?.toLowerCase() === 'made'
        || visualization?.scoring_play === true
        || /\b(?:makes|made)\b/i.test(play.description ?? '');
    $: missedShot = visualization?.shot_result?.toLowerCase() === 'missed'
        || /\b(?:misses|missed)\b/i.test(play.description ?? '');
    $: home = visualization?.home_team_abbreviation ?? 'Home';
    $: away = visualization?.away_team_abbreviation ?? 'Away';
    // College teams are keyed by ESPN id; text shows the recorded short code while colors and logos use the id.
    $: label = (team: string | null | undefined) => teamCode(play, team);
    $: league = sport === 'nba' ? 'NBA' : 'College';
    $: foulState = visualization?.home_team_fouls != null || visualization?.away_team_fouls != null;
    $: eventTeam = visualization?.team_abbreviation ?? play.team ?? '';
    // A defensive rebound or defensive foul is credited to the defense; the possession belongs to the other team.
    $: offenseTeam = visualization?.possession_team ?? eventTeam;
    $: teamPalette = teamChartDisplayPalette(eventTeam, sport);
    $: offensePalette = teamChartDisplayPalette(offenseTeam, sport);
    $: homePalette = teamChartDisplayPalette(home, sport);
    $: awayPalette = teamChartDisplayPalette(away, sport);
    $: homeVenuePalette = teamChartPalette(home, sport, play.season);
    $: homeLogo = teamLogoUrl(home, sport, play.season);
    $: defenseTeam = visualization?.defensive_team ?? (offenseTeam === home ? away : home);
    $: defensePalette = teamChartDisplayPalette(defenseTeam, sport);
    $: courtPlayers = lineupMarkers(
        visualization?.offense_player_ids, visualization?.defense_player_ids,
        visualization?.offense_names, visualization?.defense_names,
        visualization?.offense_positions, visualization?.defense_positions,
        offenseTeam, defenseTeam, offensePalette, defensePalette,
    );
    $: markerOptions = courtPlayers.map(player => ({id: `${player.side}-${player.id}`, label: playerLabel(player)}));
    $: gameDate = formatGameDate(visualization?.game_date);
    $: margin = scoreMargin(visualization?.home_score, visualization?.away_score, home, away);
    $: gameTimeLeft = formatClock(visualization?.game_seconds_remaining);
    $: credits = playCredits(visualization?.secondary_player_name, visualization?.secondary_player_role,
        visualization?.tertiary_player_name, visualization?.tertiary_player_role);
    $: offenseLineup = lineupList(visualization?.offense_player_ids, visualization?.offense_names, visualization?.offense_positions);
    $: defenseLineup = lineupList(visualization?.defense_player_ids, visualization?.defense_names, visualization?.defense_positions);

    function courtPoint(rawX?: number, rawY?: number, coordinateSystem?: string) {
        if (rawX == null || rawY == null || !Number.isFinite(rawX) || !Number.isFinite(rawY)) return null;
        if (coordinateSystem === 'court_feet') {
            return rawX >= 0 && rawX <= 50 && rawY >= 0 && rawY <= 47 ? {x: rawX, y: rawY} : null;
        }
        // Legacy evidence stored SportsDataverse's centered/transformed values.
        const legacy = nbaCenterToTablet(rawX, rawY);
        if (legacy.x >= 0 && legacy.x <= 50 && legacy.y >= 0 && legacy.y <= 47) return legacy;
        return rawX >= 0 && rawX <= 50 && rawY >= 0 && rawY <= 47 ? {x: rawX, y: rawY} : null;
    }

    function describedDistance(description: string) {
        const match = description.match(/(\d+(?:\.\d+)?)\s*[- ]\s*(?:foot|feet)\b/i);
        return match ? Number(match[1]) : undefined;
    }

    function lineupMarkers(
        offenseIds: string[] = [], defenseIds: string[] = [],
        offenseNames: string[] = [], defenseNames: string[] = [],
        offensePositions: string[] = [], defensePositions: string[] = [],
        offenseTeamName: string, defenseTeamName: string,
        offenseColors: readonly [string, string], defenseColors: readonly [string, string],
    ) {
        const offenseSlots = [[25, 11], [9, 20], [41, 20], [17, 32], [33, 32]];
        const defenseSlots = [[25, 8], [11.5, 17], [38.5, 17], [19, 28], [31, 28]];
        const marker = (side: 'offense' | 'defense') => (id: string, index: number) => {
            const names = side === 'offense' ? offenseNames : defenseNames;
            const positions = side === 'offense' ? offensePositions : defensePositions;
            const slots = side === 'offense' ? offenseSlots : defenseSlots;
            const name = names[index] && names[index] !== id ? names[index] : undefined;
            return {
                id, side, name,
                position: positions[index] || undefined,
                team: side === 'offense' ? offenseTeamName : defenseTeamName,
                palette: side === 'offense' ? offenseColors : defenseColors,
                x: slots[index][0], y: slots[index][1],
                label: name ? initials(name) : `${side === 'offense' ? 'O' : 'D'}${index + 1}`,
            };
        };
        return [...offenseIds.slice(0, 5).map(marker('offense')), ...defenseIds.slice(0, 5).map(marker('defense'))];
    }

    function initials(name: string) {
        const parts = name.trim().split(/\s+/).filter(Boolean);
        return parts.length > 1 ? `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase() : name.slice(0, 2).toUpperCase();
    }

    function lineupList(ids: string[] = [], names: string[] = [], positions: string[] = []) {
        return ids.map((id, index) => {
            const name = names[index] && names[index] !== id ? names[index] : id;
            return positions[index] ? `${name} (${positions[index]})` : name;
        }).join(' · ');
    }

    function playCredits(secondaryName?: string, secondaryRole?: string, tertiaryName?: string, tertiaryRole?: string) {
        const labels: Record<string, string> = {assist: 'Assist', steal: 'Steal', block: 'Block', 'foul drawn': 'Foul drawn'};
        return [{name: secondaryName, role: secondaryRole}, {name: tertiaryName, role: tertiaryRole}]
            .filter((credit): credit is {name: string; role: string | undefined} => Boolean(credit.name))
            .map(credit => ({name: credit.name, label: labels[credit.role ?? ''] ?? 'Also involved'}));
    }

    function formatClock(seconds?: number) {
        if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
        const whole = Math.round(seconds);
        return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
    }

    function formatGameDate(value?: string) {
        if (!value) return null;
        const parsed = new Date(/^\d{4}-\d{2}-\d{2}$/.test(value) ? `${value}T12:00:00` : value);
        return Number.isNaN(parsed.getTime())
            ? null
            : parsed.toLocaleDateString('en-US', {month: 'short', day: 'numeric', year: 'numeric'});
    }

    function scoreMargin(homeScore?: number, awayScore?: number, homeAbbr?: string, awayAbbr?: string) {
        if (homeScore == null || awayScore == null) return null;
        const difference = homeScore - awayScore;
        if (difference === 0) return 'Tied';
        return `${difference > 0 ? homeAbbr : awayAbbr} +${Math.abs(difference)}`;
    }

    function markerTextColor(palette: readonly [string, string]) {
        return colorContrastRatio(palette[0], '#F8FAFC') >= 4.5 ? '#F8FAFC' : '#07121D';
    }
</script>

<section class="tablet basketball" style={`--nba-primary:${teamPalette[0]};--nba-secondary:${teamPalette[1]};--home-primary:${homeVenuePalette[0]};--home-secondary:${homeVenuePalette[1]}`}
         aria-label={`Basketball play for ${gameLabel(play)}, event ${play.play_id}`}>
    <header>
        <div><span>{league.toUpperCase()} PLAY-BY-PLAY{gameDate ? ` · ${gameDate.toUpperCase()}` : ''}</span><h3>{gameLabel(play)} · Event #{play.play_id}</h3></div>
        <button type="button" aria-label="Close basketball play" use:hint={'Close the game view'} on:click={onclose}>×</button>
    </header>
    <div class="scorebar">
        <strong><span class="team-score" style={`--score-color:${awayPalette[0]}`}>{label(away)} {visualization?.away_score ?? '—'}</span>
            <i>–</i><span class="team-score" style={`--score-color:${homePalette[0]}`}>{label(home)} {visualization?.home_score ?? '—'}</span></strong>
        {#if margin}<span class="margin" use:hint={'The score difference after this play.'}>{margin}</span>{/if}
        <span>{visualization?.period ? periodLabel(visualization.period, sport) : 'Period —'}</span>
        <span>{visualization?.clock ?? 'Clock —'}</span>
        {#if gameTimeLeft}<span use:hint={'Time left in regulation when the play started.'}>{gameTimeLeft} game left</span>{/if}
        <b>{visualization?.event_type ?? (visualization?.shooting_play ? 'Shot' : 'Recorded event')}</b>
    </div>
    {#if foulState}
        <div class="foulbar" aria-label="Team fouls this half and bonus state after this event">
            <span>Team fouls this half</span>
            {#each [{team: away, fouls: visualization?.away_team_fouls, bonus: visualization?.away_bonus}, {team: home, fouls: visualization?.home_team_fouls, bonus: visualization?.home_bonus}] as side}
                <span class="team-fouls"><strong>{label(side.team)}</strong> {side.fouls ?? '—'}
                    {#if bonusLabel(side.bonus)}<em class:double={side.bonus === 'double_bonus'} ><HelpTip term label={bonusLabel(side.bonus) ?? ''} text={`${label(side.team)} shoots free throws on non-shooting fouls. ${BASKETBALL.bonus}`}/></em>{/if}</span>
            {/each}
        </div>
    {/if}
    <div class="body">
        <div class="court-wrap">
            <SchematicViewport label="court" focusX={shot ? shot.x * 2 : 50} focusY={shot ? shot.y / 47 * 100 : 50} selection={selectedLabel} markers={markerOptions} selectedMarker={markerOptions.find(marker => marker.label === selectedLabel)?.id ?? ''} onselect={(id) => selectedLabel = markerOptions.find(marker => marker.id === id)?.label ?? ''} onclear={() => selectedLabel = ''}>
            <svg class="court" viewBox="0 0 50 47" role="img" aria-label={shot ? 'Half court with the recorded shot coordinate marked' : 'Half court; no shot coordinate was recorded'}>
                <rect class="court-floor" x=".5" y=".5" width="49" height="46" rx=".8"/>
                <line x1="0" x2="50" y1="46.5" y2="46.5"/>
                <rect class="paint" x={court.laneX} y="0" width={court.laneWidth} height={court.laneLength}/>
                <circle cx="25" cy={court.laneLength} r={court.freeThrowRadius}/>
                <path d={`M${court.cornerLeft} ${court.arcY} A${court.arcRadius} ${court.arcRadius} 0 0 0 ${court.cornerRight} ${court.arcY}`}/>
                <path d={`M${court.cornerLeft} 0 L${court.cornerLeft} ${court.arcY} M${court.cornerRight} 0 L${court.cornerRight} ${court.arcY}`}/>
                <line x1="22" x2="28" y1="4" y2="4" class="backboard"/>
                <circle cx="25" cy={court.basketY} r={court.rimRadius} class="rim"/>
                <g class="court-brand" aria-label={`${label(home)} home-court logo`}>
                    <circle cx="25" cy="39" r="5.4"/>
                    <text x="25" y="39.4">{label(home)}</text>
                    {#if homeLogo}<image href={homeLogo} x="20.5" y="34.5" width="9" height="9" preserveAspectRatio="xMidYMid meet"/>{/if}
                </g>
                {#each courtPlayers as player}
                    <g class={`court-player ${player.side}`} class:selected={selectedLabel === playerLabel(player)} transform={`translate(${player.x} ${player.y})`} role="button" tabindex="0" aria-label={playerLabel(player)} aria-pressed={selectedLabel === playerLabel(player)} on:click={() => selectedLabel = playerLabel(player)} on:keydown={(event) => {if (['Enter', ' '].includes(event.key)) {event.preventDefault(); selectedLabel = playerLabel(player);}}}>
                        <title>{playerLabel(player)}</title>
                        <circle r="1.35" style={`fill:${player.palette[0]};stroke:${player.palette[1]}`}/>
                        <text y=".12" style={`fill:${markerTextColor(player.palette)}`}>{player.label}</text>
                    </g>
                {/each}
                {#if shot}
                    <g class:made={madeShot} class:missed={missedShot} class="shot" transform={`translate(${shot.x} ${shot.y})`}>
                        <circle r="1.45"/>
                        {#if madeShot}
                            <circle class="made-dot" r=".42"/>
                        {:else if missedShot}
                            <path d="M-1 -1 L1 1 M1 -1 L-1 1"/>
                        {/if}
                    </g>
                {/if}
            </svg>
            </SchematicViewport>
            <small>{shot ? 'The marker is the recorded shot location. Player movement is not recorded.' : 'No shot coordinate was recorded for this event.'}</small>
        </div>
        <div class="event-card">
            <span>{label(visualization?.team_abbreviation ?? play.team)}</span>
            <h4>{visualization?.player_name ?? `Recorded ${league === 'NBA' ? 'NBA' : 'college'} event`}</h4>
            {#if visualization?.player_id}<PlayerPortrait id={visualization.player_id} {sport} name={visualization.player_name ?? 'Player'}/>{/if}
            <p>{play.description}</p>
            <dl>
                <div><dt>Points if made</dt><dd>{visualization?.shot_value ?? '—'}</dd></div>
                <div><dt>Result</dt><dd>{visualization?.shot_result ?? (madeShot ? 'Made' : missedShot ? 'Missed' : 'Not recorded')}</dd></div>
                <div><dt>Distance</dt><dd>{shotDistance != null ? `${shotDistance} ft` : '—'}</dd></div>
                <div><dt><HelpTip term label="Report value" text={BASKETBALL.evidence}/></dt><dd>{play.metric_value ?? play.epa ?? '—'}</dd></div>
                {#each credits as credit}
                    <div><dt>{credit.label}</dt><dd>{credit.name}</dd></div>
                {/each}
                {#if visualization?.player_fouls != null && visualization?.player_name}
                    <div><dt>Player fouls</dt><dd>{visualization.player_fouls}{#if visualization.player_fouled_out}<em class="fouled-out"> · fouled out</em>{/if}</dd></div>
                {/if}
                {#if visualization?.possession_team && visualization.possession_team !== eventTeam}
                    <div><dt>On offense</dt><dd>{label(visualization.possession_team)}</dd></div>
                {/if}
                {#if visualization?.possession_number != null}
                    <div><dt>Possession</dt><dd>#{visualization.possession_number}</dd></div>
                {/if}
            </dl>
            {#if visualization?.offense_player_ids?.length || visualization?.defense_player_ids?.length}
                <div class="lineups">
                    <div><strong>Offense · {label(offenseTeam)}</strong><span>{offenseLineup}</span></div>
                    <div><strong>Defense · {label(defenseTeam)}</strong><span>{defenseLineup}</span></div>
                </div>
            {/if}
        </div>
    </div>
    <footer>SportsDataverse source packages: {(visualization?.source_packages ?? ['play_by_play']).join(', ')}</footer>
</section>

<style>
    .court-player {cursor:pointer}.court-player.selected circle,.court-player:focus-visible circle {stroke:#fff;stroke-width:.8}
    .tablet{border-top:3px solid var(--home-primary);background:radial-gradient(circle at 100% 0,color-mix(in srgb,var(--home-primary) 16%,transparent),transparent 24rem),linear-gradient(145deg,var(--color-surface-panel),var(--color-surface-low))}
    header,.scorebar{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:8px 16px;border-bottom:1px solid var(--line)}
    header span,.event-card>span{font:10px var(--font-mono);letter-spacing:.12em;color:var(--nba-primary)}
    h3,h4{margin:0} header button{width:32px;height:32px;border:1px solid var(--color-border-strong);border-radius:var(--radius-sm);background:var(--color-surface-control);color:var(--ink);font-size:var(--text-2xl);cursor:pointer}
    .scorebar{justify-content:flex-start;background:var(--color-surface-raised);font-size:var(--text-sm)}.scorebar strong{display:flex;align-items:center;gap:7px;margin-right:auto}.scorebar strong i{color:var(--color-text-tertiary);font-style:normal}.scorebar strong .team-score{color:var(--score-color)}.scorebar>span{color:var(--color-text-secondary)}.scorebar .margin{color:var(--ink);font-weight:600}.scorebar b{color:var(--nba-secondary)}
    .body{display:grid;grid-template-columns:minmax(300px,1.1fr) minmax(260px,.9fr);gap:16px;padding:12px 16px}.court-wrap{display:grid;gap:8px}.court{width:100%;max-height:430px;background:#d7a765;border:1px solid var(--home-secondary)}.court rect,.court line,.court circle,.court path{fill:none;stroke:#fff7e5;stroke-width:.35}.court .court-floor{fill:color-mix(in srgb,#d7a765 84%,var(--home-primary));stroke:var(--home-secondary);stroke-width:.55}.court .paint{fill:color-mix(in srgb,var(--home-primary) 15%,transparent);stroke:var(--home-secondary);stroke-opacity:.72}.court .backboard{stroke-width:.65}.court .rim{stroke:var(--home-secondary);stroke-width:.55}.court-brand circle{fill:color-mix(in srgb,var(--home-primary) 17%,transparent);stroke:var(--home-secondary);stroke-width:.3}.court-brand text{fill:var(--home-primary);font:700 1.7px var(--font-mono);text-anchor:middle;dominant-baseline:middle;opacity:.28}.court-brand image{opacity:.68;filter:drop-shadow(0 .35px .5px rgb(0 0 0 / 38%))}.court .court-player circle{stroke-width:.42}.court-player text{font:700 1.05px var(--font-mono);text-anchor:middle;dominant-baseline:middle;pointer-events:none}.shot>circle:first-child{fill:var(--nba-secondary);stroke:#fff;stroke-width:.35}.shot path{stroke:#fff;stroke-width:.45}.shot.made>circle:first-child{fill:var(--nba-primary)}.shot .made-dot{fill:#fff;stroke:none}.court-wrap small,footer{color:var(--color-text-tertiary);font-size:10px}
    .event-card{padding:12px 14px;border:1px solid color-mix(in srgb,var(--nba-primary) 48%,var(--line));background:var(--color-surface-raised)}.event-card p{color:var(--color-text-secondary);line-height:1.55}.event-card dl{display:grid;grid-template-columns:1fr 1fr;gap:8px}.event-card dl div{padding:9px;background:var(--color-surface-panel)}dt{color:var(--muted);font-size:10px;text-transform:uppercase}dd{margin:3px 0 0}.lineups{display:grid;gap:7px;margin-top:12px}.lineups div{display:grid;gap:3px;padding:8px;border:1px solid var(--line)}.lineups span{font:10px var(--font-mono);color:var(--color-text-secondary)}footer{padding:11px 20px;border-top:1px solid var(--line)}
    .foulbar{display:flex;flex-wrap:wrap;align-items:center;gap:14px;padding:9px 20px;border-bottom:1px solid var(--line);font-size:var(--text-sm);color:var(--color-text-secondary)}.foulbar>span:first-child{font:10px var(--font-mono);letter-spacing:.1em;text-transform:uppercase;color:var(--color-text-tertiary)}.team-fouls strong{color:var(--ink)}.team-fouls em{margin-left:6px;padding:2px 7px;border-radius:var(--radius-sm);border:1px solid var(--color-border-strong);font-style:normal;font-size:11px;color:var(--ink)}.team-fouls em.double{border-color:var(--nba-secondary);color:var(--nba-secondary)}.fouled-out{font-style:normal;color:var(--nba-secondary)}
    @media(max-width:760px){.body{grid-template-columns:1fr}.scorebar{flex-wrap:wrap}}
</style>
