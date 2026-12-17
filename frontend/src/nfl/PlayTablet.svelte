<script lang="ts">
    import {gameLabel} from '../reportText';
    import type {Evidence} from '../types';
    import FootballSchematic from '../football/FootballSchematic.svelte';
    import FootballTablet from '../football/FootballTablet.svelte';
    import {resolveSpecialTeams} from '../football/specialTeamsSchematic';
    import {projectNflLineup} from './nflLineup';

    import {
        buildPlaySchematic,
        defensiveLook,
        describeHash,
        describePlaymakers,
        describeQbAlignment
    } from '../football/playSchematic';
    import {colorContrastRatio, NFL_TEAM_NAMES, teamChartPalette, teamLogoUrl} from '../teamPalettes';

    export let play: Evidence;

    $: specialTeams = resolveSpecialTeams(play.visualization ?? {}, play.description ?? '');
    // Without participation data, depth-chart starters and players with snaps fill the slots no record names.
    $: lineup = projectNflLineup({...play.visualization, special_teams: specialTeams});
    $: diagramPlay = {...play, visualization: lineup.visualization};
    $: offenseTeam = specialTeams?.kicking_team ?? play.visualization?.possession_team ?? play.team ?? '';
    $: defenseTeam = specialTeams?.receiving_team ?? play.visualization?.defensive_team ?? '';
    $: homeTeam = play.visualization?.home_team_abbreviation ?? inferredHomeTeam(play.game_id) ?? offenseTeam;
    $: offensePalette = teamChartPalette(offenseTeam, 'nfl', play.season);
    $: defensePalette = teamChartPalette(defenseTeam, 'nfl', play.season);
    $: homePalette = teamChartPalette(homeTeam, 'nfl', play.season);
    $: homeTeamName = NFL_TEAM_NAMES[homeTeam.toUpperCase()] ?? homeTeam.toUpperCase();
    $: endzoneTextColor = colorContrastRatio(homePalette[0], homePalette[1]) >= 3
        ? homePalette[1]
        : colorContrastRatio(homePalette[0], '#F4F8FA') >= 4.5 ? '#F4F8FA' : '#07121D';
    $: homeLogo = teamLogoUrl(homeTeam, 'nfl', play.season);
    $: schematic = buildPlaySchematic(diagramPlay.visualization);
    $: sourcePackages = play.visualization?.source_packages ?? ['play_by_play'];
    $: offensePlayers = playerRows(play.visualization?.offense_names, play.visualization?.offense_positions);
    $: defensePlayers = playerRows(play.visualization?.defense_names, play.visualization?.defense_positions);
    $: look = defensiveLook(play.visualization ?? {});
    $: playmakers = describePlaymakers(play.visualization ?? {});

    function sourceLabel(source: string) {
        return source === 'play_by_play' ? 'Play-by-play' : source === 'participation' ? 'Participation'
            : source === 'ftn_charting' ? 'FTN charting' : source === 'depth_charts' ? 'Depth charts'
            : source === 'snap_counts' ? 'Snap counts' : source.replaceAll('_', ' ');
    }

    function inferredHomeTeam(gameId?: string) {
        const candidate = gameId?.split('_').at(-1)?.toUpperCase();
        return candidate && teamLogoUrl(candidate) ? candidate : null;
    }

    function playerRows(names: string[] = [], positions: string[] = []) {
        return names.map((name, index) => ({name, position: positions[index] ?? '—'}));
    }

    function recordedFlag(value: boolean | null | undefined, yes: string, no = 'No') {
        return value == null ? 'Not recorded' : value ? yes : no;
    }

</script>

<FootballTablet label={`Play schematic for ${gameLabel(play)}, play ${play.play_id}`}>
    <header>
        <div><span>PLAY-BY-PLAY SCHEMATIC</span>
            <h3>{gameLabel(play)}{play.visualization?.quarter ? ` · Q${play.visualization.quarter} ${play.visualization?.clock ?? ''}` : ''}</h3></div>
    </header>
    <div class="situation">
        <strong>{play.visualization?.down ? `${play.visualization.down}${play.visualization.down === 1 ? 'st' : play.visualization.down === 2 ? 'nd' : play.visualization.down === 3 ? 'rd' : 'th'} & ${play.visualization.yards_to_go ?? '?'}` : 'Situation unavailable'}</strong>
        <span>{play.visualization?.quarter ? `Q${play.visualization.quarter}` : 'Quarter —'}</span>
        <span>{play.visualization?.clock ?? 'Clock —'}</span>
        <span>{play.visualization?.possession_team ?? play.team}
            {play.visualization?.possession_score ?? '—'} – {play.visualization?.defensive_team ?? 'Opponent'}
            {play.visualization?.defensive_score ?? '—'}</span>
        <b>{play.epa?.toFixed(2)} EPA</b>
    </div>
    {#if !specialTeams}<div class="reconstruction-meta">
        <div><strong>{schematic.lineupMode === 'recorded' ? 'Recorded participants' : schematic.lineupMode === 'hybrid' ? 'Recorded participants · completed formation' : 'Formation-template lineup'}</strong>
            <span>{schematic.context.formation} · {schematic.context.offensivePersonnel} offense · {schematic.context.defensivePersonnel} defense · {schematic.context.boxCount} in box{schematic.context.boxCountRecorded ? '' : ' (estimated)'} · {schematic.context.passRusherCount} rushers{schematic.context.passRusherCountRecorded ? '' : ' (estimated)'}</span>
        </div>
        <small class="source-list">Sources: {sourcePackages.map(sourceLabel).join(' · ')}</small>
    </div>
    {#if lineup.projectedCount || lineup.playedCount}<p class="lineup-note">Participation for this play is not published yet.
        Unnamed slots show {[lineup.projectedCount ? `${lineup.projectedCount} projected starters` : '', lineup.playedCount ? `${lineup.playedCount} players with snaps in this game` : ''].filter(Boolean).join(' and ')}
        from the {play.visualization?.lineup_basis ?? 'synced roster data'}; none is confirmed on the field for this snap.</p>{/if}{/if}
    <FootballSchematic play={diagramPlay} {homeTeamName} {homeTeam} {homeLogo} {homePalette} {offensePalette} {defensePalette} {endzoneTextColor} fieldLabel={`${specialTeams ? 'Special teams diagram' : 'Reconstructed play'} on ${homeTeam}'s home field`}/>
    <div class="play-details">
        <p>{play.description}</p>
        {#if !specialTeams}
            <section class="defense-summary" aria-label={`${defenseTeam || 'Defense'} defense on this play`}>
                <h4>{defenseTeam ? `${NFL_TEAM_NAMES[defenseTeam.toUpperCase()] ?? defenseTeam} defense` : 'Defense'}</h4>
                <dl>
                    <div><dt>Look</dt><dd>{look.length ? look.join(' · ') : 'Not charted for this play'}</dd></div>
                    <div><dt>Made the play</dt><dd>{playmakers.length ? playmakers.join(' · ') : 'No defender credited in the play-by-play'}</dd></div>
                </dl>
            </section>
        {/if}
        {#if !specialTeams}<dl>
            <div>
                <dt>Formation <i>PBP</i></dt>
                <dd>{schematic.context.formation}{play.visualization?.no_huddle ? ' · No huddle' : ''}</dd>
            </div>
            <div>
                <dt>Personnel <i>PART</i></dt>
                <dd>Offense: {schematic.context.offensivePersonnel}<br/>Defense: {schematic.context.defensivePersonnel}</dd>
            </div>
            <div>
                <dt>Alignment <i>FTN</i></dt>
                <dd>{describeHash(play.visualization?.starting_hash)} · {describeQbAlignment(play.visualization ?? {})}{play.visualization?.offense_backfield_count != null ? ` · ${play.visualization.offense_backfield_count} in backfield` : ''}</dd>
            </div>
            <div>
                <dt>Box & rush <i>PART/FTN</i></dt>
                <dd>{schematic.context.boxCount} in box{schematic.context.boxCountRecorded ? '' : ' (estimated)'} · {schematic.context.passRusherCount} rushers{schematic.context.passRusherCountRecorded ? '' : ' (estimated)'} · {schematic.context.blitzerCount} blitzers{schematic.context.blitzerCountRecorded ? '' : ' (estimated)'}</dd>
            </div>
            <div>
                <dt>Play design <i>PBP/FTN</i></dt>
                <dd>{[play.visualization?.motion && 'Motion', play.visualization?.play_action && 'Play action', play.visualization?.rpo && 'RPO', play.visualization?.screen && 'Screen', play.visualization?.trick_play && 'Trick'].filter(Boolean).join(' · ') || 'No charted design tags'}</dd>
            </div>
            <div>
                <dt>Pressure <i>PART/FTN</i></dt>
                <dd>{recordedFlag(play.visualization?.pressure, 'Pressured', 'Clean')}{play.visualization?.time_to_throw != null ? ` · ${play.visualization.time_to_throw.toFixed(2)}s TTT` : ''}{play.visualization?.qb_out_of_pocket ? ' · Out of pocket' : ''}{play.visualization?.qb_fault_sack ? ' · QB-fault sack' : ''}</dd>
            </div>
            <div>
                <dt>Coverage & read <i>PART/FTN</i></dt>
                <dd>{schematic.context.coverage}{play.visualization?.read_thrown && play.visualization.read_thrown !== '0' ? ` · ${play.visualization.read_thrown} read` : ''}</dd>
            </div>
            <div>
                <dt>Target context <i>PART/FTN</i></dt>
                <dd>{play.visualization?.route ?? 'Route not recorded'}{play.visualization?.catchable_ball != null ? ` · ${play.visualization.catchable_ball ? 'Catchable' : 'Uncatchable'}` : ''}{play.visualization?.contested_ball ? ' · Contested' : ''}{play.visualization?.receiver_drop ? ' · Drop' : ''}{play.visualization?.throw_away ? ' · Throwaway' : ''}</dd>
            </div>
            <div>
                <dt>Ball movement <i>PBP</i></dt>
                <dd>{play.visualization?.pass_length ?? play.visualization?.run_gap ?? 'Not recorded'} {play.visualization?.pass_location ?? play.visualization?.run_location ?? ''}{play.visualization?.air_yards != null ? ` · ${play.visualization.air_yards} air yd` : ''}{play.visualization?.yards_after_catch != null ? ` · ${play.visualization.yards_after_catch} YAC` : ''}</dd>
            </div>
            <div>
                <dt>Primary players <i>PBP</i></dt>
                <dd>{play.visualization?.passer && play.visualization?.receiver ? `${play.visualization.passer} → ${play.visualization.receiver}` : play.visualization?.rusher ?? 'Not recorded'}</dd>
            </div>
            <div>
                <dt>Result <i>PBP</i></dt>
                <dd>{play.visualization?.yards_gained ?? '—'} yards{play.visualization?.first_down ? ' · First down' : ''}{play.visualization?.touchdown ? ' · TD' : ''}{play.visualization?.turnover ? ' · Turnover' : ''}{play.visualization?.penalty ? ' · Penalty' : ''}</dd>
            </div>
            <div>
                <dt>Game impact <i>PBP</i></dt>
                <dd>{play.epa?.toFixed(2) ?? '—'} EPA{play.visualization?.win_probability_added != null ? ` · ${(play.visualization.win_probability_added * 100).toFixed(1)} WPA` : ''}{play.visualization?.win_probability != null ? ` · ${(play.visualization.win_probability * 100).toFixed(1)}% WP` : ''}</dd>
            </div>
        </dl>{/if}
        {#if !specialTeams && (offensePlayers.length || defensePlayers.length)}
            <div class="on-field">
                <div class="on-field-heading"><strong>Recorded on-field personnel</strong><span>Identities are recorded; placement uses personnel, formation, box, rush, and coverage constraints</span></div>
                <div class="lineup-columns">
                    <section><h4>{play.visualization?.possession_team ?? play.team} offense</h4>
                        <div>{#each offensePlayers as player}<span><b>{player.position}</b>{player.name}</span>{/each}</div>
                    </section>
                    <section><h4>{play.visualization?.defensive_team ?? 'Defense'}</h4>
                        <div>{#each defensePlayers as player}<span><b>{player.position}</b>{player.name}</span>{/each}</div>
                    </section>
                </div>
            </div>
        {/if}
        <small>{specialTeams ? 'Special-teams diagrams separate recorded kick distance and return yards. No full formation or blocking assignments are reconstructed.' : 'The tablet uses recorded identities and football-context constraints wherever the local packages provide them. Exact player coordinates, individual rusher/blitzer assignments, and ball curves remain inferred because these sources do not provide tracking coordinates or assignment identities.'}</small>
    </div>
</FootballTablet>
