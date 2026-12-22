<script lang="ts">
  import {onMount, tick} from 'svelte';
  import {api} from './api';
  import Chart from './Chart.svelte';
  import {chartLayout} from './chartLayout';
  import HelpTip from './HelpTip.svelte';
  import {describe, hint} from './hint';
  import Icon from './Icon.svelte';
  import ModelText from './ModelText.svelte';
  import PlayerPortrait from './PlayerPortrait.svelte';
  import SupportingEvidence from './SupportingEvidence.svelte';
  import TabletPanel from './TabletPanel.svelte';
  import {changeVerdict, headToHeadLeader, headToHeadSeasons, metricColumns, metricFormatter, periodLabel} from './metricFormat';
  import {FOOTBALL} from './glossary';
  import {gameLabel} from './reportText';
  import {
    chartGuidance,
    chartMetric,
    chatTimestamp,
    evidenceCoverage,
    evidenceGroups,
    evidenceRoleLabel,
    isMetricRowChart,
    isTrendChart,
    keyMetrics,
    orderedCharts
  } from './reportHelpers';
  import type {PrefetchedEvidence} from './reportHelpers';
  import {revealPanel} from './revealPanel';
  import type {Claim, Evidence, Investigation, InvestigationSummary} from './types';
  import {isBasketball} from './basketball';

  type SavedReport = Investigation | InvestigationSummary;

  export let active: Investigation;
  export let conversationThread: Investigation[];
  export let activeSport: string;
  export let playerNamesById: Map<string, string>;
  export let followup: string;
  export let followupBusy: boolean;
  /** True while an analysis or download runs elsewhere; follow-ups share its progress channel, so they wait. */
  export let runInProgress = false;
  export let pendingFollowup: string;
  export let stage: string;
  export let runningInvestigationId: string;
  export let cancelling: boolean;
  /** Whether a higher value is better, by `sport:metric`; it decides who is ahead in a head-to-head. */
  export let metricDirections: Record<string, boolean | null>;
  /** What each metric means, by `sport:metric` and by `sport:label`. */
  export let metricHelp: Record<string, string> = {};
  export let firstEvidence: PrefetchedEvidence | null = null;
  export let seasonLabel: (season: number) => string;
  export let datasetLabel: (dataset: string) => string;
  export let displayDomain: (domain?: string) => string;
  export let investigationSubject: (item: SavedReport, playerNames?: Map<string, string>) => string;
  export let subjectName: (item: SavedReport, subject: Investigation['run']['subject'], playerNames?: Map<string, string>) => string;
  export let investigationWindow: (item: SavedReport) => string;
  export let focusSection: (id: string) => Promise<void>;
  export let openInvestigation: (investigation: SavedReport | null) => Promise<void>;
  export let startNewAnalysis: () => void;
  export let cancelRun: () => Promise<void>;
  export let sendFollowup: () => Promise<void>;
  /** Opens the setup page filled in from this report, so it can be changed and run as a new report. */
  export let editReport: (report: Investigation) => Promise<void>;

  let selectedEvidenceItems: Evidence[] = [];
  let selectedClaimId: string | null = null;
  let selectedPlay: Evidence | null = null;
  let evidenceLoading = false;
  let evidenceError = '';
  let evidenceRequestVersion = 0;
  let playPanelElement: HTMLElement | null = null;
  let playTrigger: HTMLElement | null = null;
  let answerHeading: HTMLElement | null = null;
  let barHeight = 0;
  let barElement: HTMLElement | null = null;
  let currentSection = 'report-answer';

  // The report bar links to each section the report has; a follow-up answer has no key metrics.
  $: sections = [
    {id: 'report-answer', label: 'Answer'},
    ...(active.run.parent_investigation_id ? [] : [{id: 'report-metrics', label: 'Key metrics'}]),
    {id: 'report-findings', label: 'Findings'},
    {id: 'report-charts', label: 'Charts'},
    {id: 'report-examples', label: 'Examples'},
    {id: 'report-method', label: 'Method'},
    {id: 'report-followups', label: 'Follow-ups'}
  ];
  $: followupTurns = conversationThread.filter(turn => turn.run.parent_investigation_id);

  // Key metrics as one stat sheet: a row per metric; the columns are the periods, or the two subjects in a head-to-head.
  function statSheet(result: Investigation, directions: Record<string, boolean | null>) {
    const rows = keyMetrics(result).map(metric => {
      const period = metricColumns(metric, result.aggregate_evidence, result.run.scope, seasonLabel);
      const direction = directions[`${result.run.sport ?? 'nfl'}:${metric.metric}`];
      const seasons = result.run.comparison_subject ? headToHeadSeasons(metric, result.aggregate_evidence) : [];
      const values = seasons.length ? seasons.flatMap(item => [item.baseline_value, item.comparison_value]) : period.columns.map(column => column.value);
      const format = metricFormatter(metric, values);
      // A change that rounds to zero at the shown precision is no change, whatever its sign underneath.
      const unchanged = /^[+\-−]?0([.,]0+)?(\s|$)/.test(format.change(metric.value));
      return {
        metric, period, direction, seasons, format,
        label: String((seasons.length ? metric.context?.metric_label ?? metric.label : metric.label) ?? ''),
        verdict: result.run.comparison_subject ? '' : unchanged && direction != null ? 'No change' : changeVerdict(metric.value, direction)
      };
    });
    // "Published points per game, Published rebounds per game…": name the source once, in the header.
    const prefix = rows.length > 1 && rows.every(row => row.label.startsWith('Published ')) ? 'Published ' : '';
    if (prefix) rows.forEach(row => { row.label = row.label.slice(prefix.length).replace(/^./, (letter: string) => letter.toUpperCase()); });
    // Every metric shares the report's periods; one without middle seasons recorded has only the first and last.
    const labels = rows.reduce<string[]>((longest, row) => row.period.columns.length > longest.length
        ? row.period.columns.map(column => column.label) : longest, []);
    const first = rows[0]?.period.columns;
    const names: [string, string] = first ? [first[0].label, first[first.length - 1].label] : ['', ''];
    return {rows, labels, names, source: prefix ? 'published season statistics' : ''};
  }

  $: sheet = statSheet(active, metricDirections);
  $: explainMetric = (name: string | undefined) => name ? metricHelp[`${active.run.sport ?? 'nfl'}:${name}`] ?? '' : '';
  const SECTION_HINTS: Record<string, string> = {
    'report-answer': 'The short answer to your question.',
    'report-metrics': 'The main numbers for each period, and how they changed.',
    'report-findings': 'What the data shows, with the evidence behind each point.',
    'report-charts': 'The measurements behind the findings, drawn.',
    'report-examples': 'Real plays or games that show the pattern, and some that go against it.',
    'report-method': 'How the numbers were calculated, their limits and their sources.',
    'report-followups': 'Ask more about this report and see earlier answers.'
  };

  async function goToSection(id: string) {
    const section = document.getElementById(id);
    if (!section) return;
    if (section instanceof HTMLDetailsElement) section.open = true;
    await tick();
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
    section.scrollIntoView?.({block: 'start', behavior: reduceMotion ? 'auto' : 'smooth'});
    section.focus({preventScroll: true});
    currentSection = id;
  }

  // The section whose top has passed just under the bar is the one being read; the last one wins at the bottom of the page.
  function followCurrentSection() {
    const atBottom = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
    let current = sections[0]?.id ?? currentSection;
    for (const section of sections) {
      const element = document.getElementById(section.id);
      if (element && (atBottom || element.getBoundingClientRect().top <= barHeight + 96)) current = section.id;
    }
    currentSection = current;
  }

  onMount(() => {
    // The sticky evidence panel and section scrolling sit below the bar, so its height is kept current.
    const measure = () => { barHeight = barElement?.offsetHeight ?? 0; };
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    if (barElement) resize?.observe(barElement);
    measure();
    let frame = 0;
    const onScroll = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(followCurrentSection);
    };
    window.addEventListener('scroll', onScroll, {passive: true});
    return () => {
      window.removeEventListener('scroll', onScroll);
      cancelAnimationFrame(frame);
      resize?.disconnect();
    };
  });

  $: selectedClaim = active.claims.find((claim) => claim.claim_id === selectedClaimId) ?? null;
  // The heading mounts with the report, so a reader starts at the answer.
  $: answerHeading?.focus({preventScroll: true});

  function problemMessage(problem: unknown) {
    return problem instanceof Error ? problem.message : String(problem);
  }

  // A single play's value is a count on that play, not the per-game rate it was chosen for ("3.0 points", not "3.0 points per game").
  function playValue(play: Evidence) {
    if (play.metric_value == null) return 'Play evidence';
    const name = (play.selection_metric ?? 'value').replace(/^Published\s+/i, '')
        .replace(/\s+per\s+(game|possession|100\b.*)$/i, '').replace(/\s+percentage$/i, '');
    return `${play.metric_value > 0 ? '+' : ''}${play.metric_value.toFixed(1)} ${name}`;
  }

  function supplementalChart(chart: Investigation['charts'][number]) {
    return active?.run.sport === 'soccer' && (chart.specification.usermeta as {reportSection?: string})?.reportSection === 'supplemental';
  }

  function reportPeriods(result: Investigation) {
    const {baseline: start, comparison: end, comparison_design: design} = result.run.scope;
    if (result.run.comparison_subject) {
      return {baseline: subjectName(result, result.run.subject), comparison: subjectName(result, result.run.comparison_subject)};
    }
    return {baseline: periodLabel(start, design, seasonLabel), comparison: periodLabel(end, design, seasonLabel)};
  }

  function evidenceLeader(result: Investigation) {
    if (!result.run.comparison_subject) return null;
    const {baseline, comparison} = reportPeriods(result);
    return (item: Evidence) => headToHeadLeader(item.value, metricDirections[`${result.run.sport ?? 'nfl'}:${item.metric}`], [baseline, comparison]);
  }

  async function inspect(identifier: string) {
    const requestVersion = ++evidenceRequestVersion;
    selectedClaimId = null;
    selectedEvidenceItems = [];
    evidenceLoading = true;
    evidenceError = '';
    try {
      const evidence = await api.evidence(active.run.investigation_id, identifier) as Evidence;
      if (requestVersion !== evidenceRequestVersion) return;
      selectedEvidenceItems = [evidence];
      // Tablets initially receive the report's saved example. Replace it with
      // the enriched API response (cached shots, historical context, etc.).
      if (selectedPlay?.evidence_id === identifier) selectedPlay = evidence;
    } catch (problem) {
      if (requestVersion === evidenceRequestVersion) evidenceError = problemMessage(problem);
    } finally {
      if (requestVersion === evidenceRequestVersion) evidenceLoading = false;
    }
  }

  async function inspectFinding(claim: Claim, prefetched?: Promise<Evidence[]>) {
    const requestVersion = ++evidenceRequestVersion;
    selectedClaimId = claim.claim_id;
    selectedEvidenceItems = [];
    evidenceLoading = true;
    evidenceError = '';
    try {
      const evidence = await (prefetched ?? api.evidenceBatch(active.run.investigation_id, claim.evidence_ids));
      if (requestVersion !== evidenceRequestVersion) return;
      selectedEvidenceItems = evidence;
    } catch (problem) {
      if (requestVersion === evidenceRequestVersion) evidenceError = problemMessage(problem);
    } finally {
      if (requestVersion === evidenceRequestVersion) evidenceLoading = false;
    }
  }

  function openPlay(play: Evidence) {
    playTrigger = document.activeElement as HTMLElement | null;
    selectedPlay = play;
    void inspect(play.evidence_id);
    void revealPanel(() => playPanelElement, 'start');
  }

  async function closePlay() {
    selectedPlay = null;
    await tick();
    playTrigger?.focus();
  }

  // A report opens on its first finding's evidence, using the request App started while the report loaded.
  if (active.claims[0]) {
    const prefetched = firstEvidence?.investigationId === active.run.investigation_id
        && firstEvidence.claimId === active.claims[0].claim_id ? firstEvidence.request : undefined;
    void inspectFinding(active.claims[0], prefetched);
  }
</script>

<div class="report-view" style={`--report-bar-height: ${barHeight}px`}>
<div class="report-bar" bind:this={barElement}>
  <div class="report-bar-nav">
    {#if followupTurns.length}
      <nav class="report-tabs" aria-label="Report and follow-ups">
        {#each conversationThread as turn}
          <button type="button" class:active={active.run.investigation_id === turn.run.investigation_id}
                  aria-pressed={active.run.investigation_id === turn.run.investigation_id}
                  use:hint={turn.run.parent_investigation_id ? turn.run.question : 'The original report.'} on:click={() => openInvestigation(turn)}>
            {turn.run.parent_investigation_id ? `Follow-up ${followupTurns.indexOf(turn) + 1}` : 'Report'}
          </button>
        {/each}
      </nav>
    {/if}
    <nav class="report-sections" aria-label="Report sections">
      {#each sections as section}
        <button type="button" class:active={currentSection === section.id} aria-current={currentSection === section.id ? 'location' : undefined}
                use:hint={SECTION_HINTS[section.id]} on:click={() => goToSection(section.id)}>{section.label}</button>
      {/each}
    </nav>
  </div>
  <div class="report-actions">
    <button type="button" class="export" use:hint={'Opens the setup with these choices filled in. This report stays saved.'} on:click={() => editReport(conversationThread[0] ?? active)}>Edit and rerun
      <Icon name="wand" size={17}/>
    </button>
    <a class="export" use:hint={'Download the report as a web page (HTML) that opens without this app.'} href={`/api/investigations/${active.run.investigation_id}/export?format=html`}>Export report
      <Icon name="file-download" size={17}/>
    </a>
    <button type="button" class="export" use:hint={'Jump to the question box at the bottom.'} on:click={() => focusSection('followup-question')}>Ask a follow-up
      <Icon name="send" size={17}/>
    </button>
  </div>
</div>
<!-- Two columns on a wide screen: the answer and findings on the left, key metrics and evidence on the right. -->
<div class="report-top">
<section class="report-hero" id="report-answer" tabindex="-1" aria-label="Answer">
  <div class="report-summary">
    <p class="report-question"><span>Your question</span>{active.run.question}</p>
    <h2 bind:this={answerHeading} tabindex="-1">The answer</h2>
    {#if active.run.subject?.type === 'player'}
      <PlayerPortrait id={active.run.subject.id} sport={active.run.sport ?? 'nfl'} name={investigationSubject(active, playerNamesById)}
                      historical={active.run.sport === 'cfb'}/>
    {/if}
    <p><ModelText text={active.summary}/></p>
    <div class="report-meta" aria-label="Report scope">
      <span>{investigationSubject(active, playerNamesById)}</span>
      <span>{displayDomain(active.run.analysis_domain)}</span>
      <span>{investigationWindow(active)}</span>
      <span>{active.claims.length} {active.claims.length === 1 ? 'finding' : 'findings'}</span>
      <span>{#if active.fallback_used}<HelpTip term label="Calculated summary" text="The AI model did not write this one. The summary was put together from the calculated numbers."/>{:else}Written by the AI analyst{/if}</span>
    </div>
  </div>
</section>
{#if !active.run.parent_investigation_id}
  <section class="key-metrics" id="report-metrics" tabindex="-1" aria-label={active.run.comparison_subject ? 'Key metric comparison' : 'Key metric changes'}>
    <h2 class="sr-only">{active.run.comparison_subject ? 'Key metric comparison' : 'Key metric changes'}</h2>
    {#if active.run.comparison_subject && active.run.scope.baseline.season < active.run.scope.comparison.season}
      <p class="key-metrics-note">Each season is compared on its own; there is no combined multi-season value.</p>
    {/if}
    {#if sheet.rows.length}
      <!-- This overflow region needs keyboard focus for horizontal scrolling on narrow screens. -->
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <div class="stat-sheet-scroll" role="region" tabindex="0"
           aria-label={active.run.comparison_subject ? 'Key metric comparison table' : 'Key metric changes table'}>
        <table class="stat-sheet">
          {#if active.run.comparison_subject}
            <thead><tr><th scope="col">Metric</th><th scope="col">{sheet.names[0]}</th><th scope="col">{sheet.names[1]}</th>
              <th scope="col"><HelpTip term label="Difference" text={`${sheet.names[1]} minus ${sheet.names[0]}.`}/></th>
              <th scope="col"><HelpTip term label="Ahead" text="Who has the better number. When lower is better, the lower number is ahead. A dash means a tie, or a metric with no better direction."/></th></tr></thead>
            {#each sheet.rows as row}
              {#if row.seasons.length}
                <tbody>
                  <tr class="stat-group"><th scope="rowgroup" colspan="5"><HelpTip term label={row.label} text={explainMetric(row.metric.metric)}/></th></tr>
                  {#each row.seasons as item}
                    <tr><th scope="row">{item.context?.season_label ?? seasonLabel(Number(item.context?.season))}</th>
                      <td><span class="stat-value">{row.format.value(item.baseline_value)}</span></td>
                      <td><span class="stat-value">{row.format.value(item.comparison_value)}</span></td>
                      <td class="stat-change">{row.format.change(item.value)}</td>
                      <td>{headToHeadLeader(item.value, row.direction, sheet.names) || '—'}</td></tr>
                  {/each}
                </tbody>
              {:else}
                <tbody>
                  <tr><th scope="row"><HelpTip term label={row.label} text={explainMetric(row.metric.metric)}/></th>
                    {#each row.period.columns as column}
                      <td><span class="stat-value">{row.format.value(column.value)}</span>
                        {#if column.sample != null}<small>Sample {column.sample.toLocaleString()}</small>{/if}</td>
                    {/each}
                    <td class="stat-change">{row.format.change(row.metric.value)}</td>
                    <td>{headToHeadLeader(row.metric.value, row.direction, sheet.names) || '—'}</td></tr>
                </tbody>
              {/if}
            {/each}
          {:else}
            <thead><tr><th scope="col">Metric{#if sheet.source}<small>{sheet.source}</small>{/if}</th>{#each sheet.labels as label}<th scope="col">{label}</th>{/each}
              <th scope="col"><HelpTip term label={`Change${sheet.labels.length > 2 ? `, ${sheet.labels[0]} to ${sheet.labels.at(-1)}` : ''}`}
                text={`${sheet.names[1]} minus ${sheet.names[0]}. “Better” and “Worse” allow for metrics where lower is better. “pct pts” means percentage points.`}/></th>
              <th scope="col"><span class="sr-only">Better or worse</span></th></tr></thead>
            <tbody>
              {#each sheet.rows as row}
                <tr><th scope="row"><HelpTip term label={row.label} text={explainMetric(row.metric.metric)}/>
                  {#if row.period.middleSeasonsMissing}<small>Middle seasons aren't recorded for this metric.</small>{/if}</th>
                  {#each sheet.labels as label}
                    {@const column = row.period.columns.find(item => item.label === label)}
                    <td>{#if column}<span class="stat-value">{row.format.value(column.value)}</span>
                      {#if column.sample != null}<small use:hint={'How many games, plays or possessions this number is based on.'}>n={column.sample.toLocaleString()}</small>{/if}{:else}—{/if}</td>
                  {/each}
                  <td class="stat-change">{row.format.change(row.metric.value)}</td>
                  <td>{#if row.verdict}<em class:worse={row.verdict === 'Worse'} class:even={row.verdict === 'No change'}>{row.verdict}</em>{/if}</td></tr>
              {/each}
            </tbody>
          {/if}
        </table>
      </div>
    {:else}<p>No comparable metric values are available for these periods. Review the limitations below or adjust your periods and data sources.</p>{/if}
  </section>
{/if}
<div class="report-grid">
  <section class="findings" id="report-findings" tabindex="-1" aria-labelledby="report-findings-heading">
    <div class="section-title"><h2 id="report-findings-heading">Core findings</h2><small>Each one links to its evidence</small></div>
    <details class="reading-guide">
      <summary use:hint={'What measured, interpretation and confidence mean.'}>How to read these findings</summary>
      <p><strong>Measured</strong> findings are calculated from recorded data. <strong>Interpretations</strong> are possible explanations, not proof of a cause.
        <strong>Confidence</strong> is how strongly the evidence supports a finding, not the chance that it is true.</p></details>
    {#each active.claims as claim, index}
      <button
          class="finding"
          class:selected={selectedClaimId === claim.claim_id}
          type="button"
          aria-pressed={selectedClaimId === claim.claim_id}
          use:describe={'Shows the evidence for this finding.'}
          on:click={() => inspectFinding(claim)}
      >
        <span class="sr-only">Inspect evidence for finding {index + 1}: </span>
        <span class="finding-number" aria-hidden="true">{String(index + 1).padStart(2, '0')}</span>
        <span class="finding-content"><span class="claim-meta"><span
            class:interpretation={claim.claim_type === 'interpretation'}
            use:hint={claim.claim_type === 'measured' ? 'Calculated from recorded data.' : 'A possible explanation, not proof of a cause.'}>{claim.claim_type}</span><i
            use:hint={'How strongly the evidence supports this finding. It is not the chance that it is true.'}>{claim.confidence}
          confidence</i></span><span
            class="finding-statement"><ModelText text={claim.statement}/></span><span class="citations" aria-hidden="true"><span>{claim.evidence_ids.length} {claim.evidence_ids.length === 1 ? 'source' : 'sources'}</span></span></span>
        <span class="finding-inspect" use:hint={'Show the evidence for this finding.'}><Icon name="search" size={17}/></span>
      </button>
      {#if selectedClaimId === claim.claim_id}
        <div class="mobile-evidence">
          <SupportingEvidence items={selectedEvidenceItems} loading={evidenceLoading} error={evidenceError} retry={() => inspectFinding(claim)}
                              periods={reportPeriods(active)} leader={evidenceLeader(active)}/>
        </div>
      {/if}
    {:else}<p class="empty-state">No findings could be supported by these data. Check the methodology below, then try different periods or download additional
      sources.</p>
      <button type="button" use:hint={'Go back to the setup.'} on:click={startNewAnalysis}>Adjust analysis</button>
    {/each}
  </section>
  <aside class="evidence-panel desktop-evidence" class:empty-evidence-panel={!selectedClaim}>
    {#if selectedClaim}<p class="selected-finding-label">Finding {active.claims.indexOf(selectedClaim) + 1}</p>
      <SupportingEvidence items={selectedEvidenceItems} loading={evidenceLoading} error={evidenceError}
                          retry={() => selectedClaim && inspectFinding(selectedClaim)} periods={reportPeriods(active)} leader={evidenceLeader(active)}/>
    {:else}<p class="evidence-panel-empty">Select a finding to see its supporting evidence.</p>{/if}
  </aside>
</div>
</div>
<section class="charts" id="report-charts" tabindex="-1" aria-label="Charts">
  <div class="section-title"><h2>Performance comparisons</h2>
    {#if active.charts.length}<small>The measurements behind the findings. Exact values are listed under each chart.</small>{/if}
  </div>
  {#if !active.charts.length}<p class="empty-state">No charts were produced for this analysis. The findings and supporting evidence above contain the available
    measurements.</p>{/if}
  <div class="chart-grid">
    {#each orderedCharts(active.charts.filter(chart => !supplementalChart(chart))) as chart}
      <article use:chartLayout class:chart-trend={isTrendChart(chart.specification)}
               class:chart-metric-group={isMetricRowChart(chart.specification)}>
        <div class="chart-title"><h3>{chart.title}</h3><HelpTip label={chartMetric(chart.specification)} text={explainMetric(chartMetric(chart.specification))}/></div>
        {#if chartGuidance(chart.specification)}<p class="chart-note">{chartGuidance(chart.specification)}</p>{/if}
        <Chart specification={chart.specification} team={active.run.comparison_subject ? '' : active.run.subject?.team_id ?? active.run.scope.team}
               sport={active.run.sport ?? 'nfl'} season={active.run.scope.comparison.season} title={chart.title} {explainMetric}/>
      </article>
    {/each}
  </div>
  {#if active.charts.some(supplementalChart)}
    <details class="supplemental-charts">
      <summary use:hint={'Extra charts that cover only some of the games.'}>Calculations on part of the data ({active.charts.filter(supplementalChart).length})</summary>
      <p class="section-help">These cover only some of the matches, such as home games. A gap here does not mean the overall numbers are missing.</p>
      <div class="chart-grid">
        {#each orderedCharts(active.charts.filter(supplementalChart)) as chart}
          <article use:chartLayout class:chart-trend={isTrendChart(chart.specification)} class:chart-metric-group={isMetricRowChart(chart.specification)}>
            <h3>{chart.title}</h3>
            <Chart specification={chart.specification} team={active.run.comparison_subject ? '' : active.run.subject?.team_id ?? active.run.scope.team}
              sport={active.run.sport ?? 'nfl'} season={active.run.scope.comparison.season} title={chart.title} {explainMetric}/>
          </article>
        {/each}
      </div>
    </details>
  {/if}
</section>
<section class="plays" id="report-examples" tabindex="-1" aria-label="Examples">
  <div class="section-title">
    <h2>Representative {isBasketball(activeSport) ? 'possessions' : activeSport === 'soccer' ? 'matches' : activeSport === 'cfb' && !active.play_evidence.some(play => play.play_id !== 0) ? 'games' : 'plays'}</h2><small>Examples
    from {active.run.comparison_subject ? 'each subject' : 'both periods'}—not the entire
    sample</small>
  </div>
  <p class="section-help">Select a {activeSport === 'soccer' ? 'match' : isBasketball(activeSport) ? 'possession' : 'play'} to see it in detail.{#if ['nfl', 'cfb'].includes(activeSport) && active.play_evidence.some(play => play.epa != null)}
    The number beside each one is its <HelpTip term label="EPA" text={FOOTBALL.epa}/>.{/if}</p>
  <dl class="play-tag-legend">
    <div><dt>Typical</dt><dd>close to the usual result</dd></div>
    <div><dt>Metric example</dt><dd>shows a chosen metric at work, often a big gain or loss</dd></div>
    <div><dt>Supports change</dt><dd>fits the overall finding</dd></div>
    <div><dt>Counterexample</dt><dd>runs against it</dd></div>
  </dl>
  {#if !active.play_evidence.length}<p class="empty-state">No representative plays are available for this analysis. Review the numerical evidence and source
    limitations above.</p>{/if}
  {#each evidenceGroups(active.play_evidence, reportPeriods(active)) as group}
    <div class="evidence-window-group">
      <div class="evidence-window-heading">
        <strong>{group.label}</strong>
        <small>{evidenceCoverage(group.plays, isBasketball(activeSport) ? 'possessions' : activeSport === 'soccer' ? 'matches' : 'plays')}</small>
      </div>
      <div class="play-list">
        {#each group.plays as play}
          <button class:selected={selectedPlay?.evidence_id === play.evidence_id}
                  aria-expanded={selectedPlay?.evidence_id === play.evidence_id}
                  use:hint={'Open the details below the list.'} on:click={() => openPlay(play)}><span class="sr-only">Inspect {evidenceRoleLabel(play)} evidence from {gameLabel(play)}: </span><span class="play-tag"
                                                        class:supporting={play.evidence_role ? play.evidence_role !== 'counterexample' : play.supporting}
                                                        class:typical={play.evidence_role === 'typical'}>{evidenceRoleLabel(play)}</span>
            <span class="play-reference"><strong>{gameLabel(play)}</strong>
              {#if play.season && (active.run.comparison_subject || active.run.scope.baseline.season !== active.run.scope.comparison.season)}<small>{seasonLabel(play.season)} season</small>{/if}</span>
            <span class="play-description"><span>{play.description}</span>
              {#if play.selection_reason}<small>{play.selection_reason}</small>{/if}</span><b
                class="play-epa">{play.epa != null ? `${play.epa.toFixed(2)} EPA${['nfl', 'cfb'].includes(activeSport) && ['defense', 'defender'].includes(active.run.analysis_domain ?? '') ? ' allowed' : ''}` : playValue(play)}</b>
          </button>
        {/each}
      </div>
    </div>
  {/each}
  {#if selectedPlay}
    <div class="play-panel" bind:this={playPanelElement} tabindex="-1" role="region" aria-label="Selected play details">
      <TabletPanel play={selectedPlay} investigationId={active.run.investigation_id} onclose={closePlay}/>
    </div>
  {/if}
</section>
<details class="methodology" id="report-method" tabindex="-1">
  <summary use:hint={'Methods, limits, data sources and each calculation step.'}>How this analysis was calculated</summary>
  <h3>Methodology and limitations</h3>
  {#each active.methodological_caveats as caveat}<p>{caveat}</p>{/each}
  <p>{active.run.comparison_subject ? `Differences are ${reportPeriods(active).comparison} minus ${reportPeriods(active).baseline}.` : `Each change is ${reportPeriods(active).comparison} minus ${reportPeriods(active).baseline}.`}
    {active.fallback_used ? 'This summary was calculated without an AI model.' : `Written by the AI model ${active.model_id ?? 'configured for this app'}.`}
    Measured findings come from recorded data; interpretations describe possible
    explanations.</p>
  <h3>Sources</h3>
  {#each active.dataset_manifests ?? [] as manifest}<p>{datasetLabel(manifest.dataset)} · {manifest.season} · {manifest.row_count.toLocaleString()}
    rows<small>{manifest.attribution ?? ''} {manifest.license ?? ''}</small><small>{manifest.source_url ?? ''}</small><small>Source
      record: {manifest.manifest_id} · SHA-256: {manifest.sha256}</small></p>{:else}<p>Source details are available in the exported report.</p>{/each}
  <h3>Analysis tools</h3>
  {#each active.executions ?? [] as execution}
    <details class="execution-detail">
      <summary use:hint={'The settings and result size of this step, and the query it ran if there was one.'}>{execution.tool.replaceAll('_', ' ')}{execution.duration_ms != null ? ` · ${execution.duration_ms} ms` : ''}</summary>
      <p>Version: {execution.version ?? 'Not recorded'}</p>
      <pre>{JSON.stringify(execution.parameters ?? {}, null, 2)}</pre>
      {#if execution.sql}
        <pre>{execution.sql}</pre>
      {/if}<p>Sources: {execution.dataset_manifest_ids?.join(', ') ?? 'See source records above'}</p></details>
  {:else}<p>No separate execution records were saved with this report.</p>{/each}
</details>
<section class="conversation" id="report-followups" tabindex="-1" aria-label="Follow-up questions">
  <div class="conversation-header">
    <div>
      <h2>Ask about this report</h2>
      <p>Questions and answers are saved with this report. Select an answer to see its evidence.</p>
    </div>
    <span class="conversation-count">{Math.max(0, conversationThread.length - 1)} follow-up{conversationThread.length === 2 ? '' : 's'}</span>
  </div>
  <div class="conversation-messages" aria-live="polite">
    {#each conversationThread as turn}
      {#if !turn.run.parent_investigation_id}
        <button class="thread-origin" class:selected={active.run.investigation_id === turn.run.investigation_id} type="button"
                use:hint={'Go back to the original report.'} on:click={() => openInvestigation(turn)}>
          <small>Report question</small><span>{turn.run.question}</span>
          <em>{active.run.investigation_id === turn.run.investigation_id ? 'Showing the report' : 'Back to the report'}</em>
        </button>
      {:else}
      <article class="chat-row user-row">
        <span class="chat-avatar user-avatar">You</span>
        <div class="chat-bubble user-bubble">
          <div class="chat-message-meta"><small>Follow-up {conversationThread.filter(item => item.run.parent_investigation_id).indexOf(turn) + 1}</small>
            <time datetime={turn.run.created_at}>{chatTimestamp(turn.run.created_at)}</time>
          </div>
          <p>{turn.run.question}</p></div>
      </article>
      <div class="chat-row analyst-row">
        <span class="chat-avatar analyst-avatar"><Icon name="sports-analyst" size={24}/></span>
        <button class="chat-bubble analyst-bubble" class:selected={active.run.investigation_id === turn.run.investigation_id}
                type="button" on:click={() => openInvestigation(turn)}>
          <div class="chat-message-meta"><small>Open Sports Analyst</small>
            <time datetime={turn.run.created_at}>{chatTimestamp(turn.run.created_at)}</time>
          </div>
          <p><ModelText text={turn.summary}/></p>
          <span>{active.run.investigation_id === turn.run.investigation_id ? 'Viewing this answer' : 'View answer and evidence'}
            <Icon name="arrow-right" size={15}/></span>
        </button>
      </div>
      {/if}
    {/each}
    {#if pendingFollowup}
      <article class="chat-row user-row pending-message">
        <span class="chat-avatar user-avatar">You</span>
        <div class="chat-bubble user-bubble"><small>New follow-up</small>
          <p>{pendingFollowup}</p></div>
      </article>
      <article class="chat-row analyst-row pending-message">
        <span class="chat-avatar analyst-avatar"><Icon name="sports-analyst" size={24}/></span>
        <div class="chat-bubble analyst-bubble typing"><small>Open Sports Analyst</small>
          <span class="typing-dots" aria-label="Analyzing follow-up"><i></i><i></i><i></i></span>
          <p>{stage || 'Planning the next evidence-backed analysis…'}</p>
          <button class="cancel-run" type="button" disabled={!runningInvestigationId || cancelling} use:hint={'Stop this answer. The report is not affected.'} on:click={cancelRun}>
            {cancelling ? 'Cancelling…' : 'Cancel follow-up'}
          </button></div>
      </article>
    {/if}
  </div>
</section>
<!-- Pinned to the bottom of the screen while the report is read, so a follow-up can be asked from anywhere in it. -->
<div class="chat-composer followup-dock">
  <textarea id="followup-question" use:hint={'The answer uses the data in this report and runs new calculations when it needs them.'} bind:value={followup} rows="1" disabled={followupBusy || runInProgress}
            aria-label="Ask a follow-up question" aria-describedby="followup-hint"
            placeholder={runInProgress ? 'Follow-ups open when the running analysis or download finishes' : 'Ask a follow-up about this report…'}
            on:keydown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey) {
                    event.preventDefault();
                    sendFollowup();
                }
            }}></textarea>
  <button type="button" disabled={followupBusy || runInProgress || !followup.trim()} use:hint={followup.trim() ? 'Send your question.' : 'Type a question first.'} on:click={sendFollowup}>
    {followupBusy ? 'Analyzing' : 'Send'}
    <Icon name="send" size={18}/>
  </button>
  <small id="followup-hint">Enter to send · Shift+Enter for a new line</small>
</div>
</div>
