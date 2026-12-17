export interface MetricValue {metric: string; value: number; display_value?: string; unit?: string; [key: string]: unknown}

export function chartComparisonKind(spec: Record<string, unknown>) {
  const meta = spec.usermeta as {comparisonKind?: string; seriesField?: string} | undefined;
  return meta?.comparisonKind ?? (meta?.seriesField === 'season' ? 'season-trend' : 'period-comparison');
}

export function chartSeriesLabels(spec: Record<string, unknown>): string[] {
  const meta = spec.usermeta as {seriesField?: string; seriesLabels?: string[]; colorField?: string; colorLabels?: string[]} | undefined;
  const values = (spec.data as {values?: MetricValue[]})?.values ?? [];
  return [...new Set([...(meta?.colorLabels ?? meta?.seriesLabels ?? []).map(String),
    ...values.map(row => String(row[meta?.colorField ?? meta?.seriesField ?? 'window']))])];
}

export function chartGuidance(spec: Record<string, unknown>): string {
  const meta = spec.usermeta as {chartKind?: string; description?: string} | undefined;
  if (meta?.chartKind !== 'metric-rows') return '';
  if (meta.description) return meta.description;
  const kind = chartComparisonKind(spec);
  return `Each metric has its own vertical scale. ${kind === 'season-trend' ? 'Seasons run left to right.'
    : kind === 'subject-trend' ? 'Seasons run left to right, with one line for each side.'
    : kind === 'subject-comparison' ? 'The two subjects sit side by side.' : 'Compare the selected periods left to right.'} Values are labelled directly; hover or open exact values for details.`;
}

export function comparisonRows(spec: Record<string, unknown>) {
  const meta = spec.usermeta as {chartKind?: string; seriesField?: string; seriesLabels?: string[]; colorField?: string} | undefined;
  if (meta?.chartKind !== 'metric-rows' || !meta.seriesField) return [];
  const field = meta.seriesField;
  // A two-line season chart names both the season and the side; a first-to-last change across sides means nothing.
  const sides = chartComparisonKind(spec) === 'subject-trend' && meta.colorField ? meta.colorField : '';
  const values = ((spec.data as {values?: MetricValue[]})?.values ?? [])
    .filter(row => typeof row.metric === 'string' && typeof row.value === 'number' && Number.isFinite(row.value));
  const groups = new Map<string, MetricValue[]>();
  const ranks = new Map<string, number>();
  meta.seriesLabels?.forEach((label, index) => {if (!ranks.has(label)) ranks.set(label, index);});
  const rank = (row: MetricValue) => ranks.get(String(row[field])) ?? (meta.seriesLabels ? -1 : 0);
  for (const row of values) {
    const entries = groups.get(row.metric);
    if (entries) entries.push(row);
    else groups.set(row.metric, [row]);
  }
  return [...groups].map(([metric, entries]) => {
    entries.sort((a, b) => rank(a) - rank(b));
    const first = entries[0], last = entries.at(-1)!;
    const percentage = ['percentage', 'rate', 'proportion'].includes(first.unit ?? '') && entries.every(row => Math.abs(row.value) <= 1);
    const change = (last.value - first.value) * (percentage ? 100 : 1);
    return {metric, entries: entries.map(row => ({series: sides ? `${row[field]} · ${row[sides]}` : String(row[field]),
      value: (row.display_value ?? String(row.value)).replace(/^\+/, ''),
      context: typeof row.context_label === 'string' && row.context_label !== 'Not recorded' && row.context_label !== String(row[field])
        ? row.context_label : '',
      sample: typeof row.sample_size === 'number' ? row.sample_size : undefined})),
      change: entries.length > 1 && !['grouped-observations', 'monthly-trend', 'subject-trend'].includes(chartComparisonKind(spec))
        ? `${change > 0 ? '+' : ''}${Number(change.toFixed(3))}${percentage || ['percent_points', 'percentage_points'].includes(first.unit ?? '') ? ' pct pts' : first.unit ? ` ${first.unit}` : ''}` : null};
  });
}

/** Every season in a range keeps its axis label; Vega's overlap pruning otherwise drops middle years.
 *  Longer ranges tilt the labels so they still fit. */
export function showEverySeason(spec: Record<string, unknown>) {
  const seasons = new Set(((spec.data as {values?: Record<string, unknown>[]})?.values ?? []).map(row => row.season).filter(season => season != null));
  if (seasons.size < 2) return spec;
  const tilt = seasons.size > 6 ? {labelAngle: -40, labelAlign: 'right', labelBaseline: 'middle'} : {};
  const visit = (node: unknown): unknown => {
    if (Array.isArray(node)) return node.map(visit);
    if (!node || typeof node !== 'object') return node;
    return Object.fromEntries(Object.entries(node).map(([key, value]) =>
      [key, key === 'x' && (value as {field?: string})?.field === 'season'
        ? {...value as object, axis: {...(value as {axis?: object}).axis, labelOverlap: false, ...tilt}} : visit(value)]));
  };
  return visit(spec) as Record<string, unknown>;
}

export function filterMetric(spec: Record<string, unknown>, metric: string) {
  if (!metric) return spec;
  return {...spec, data: {...spec.data as object, values: ((spec.data as {values?: MetricValue[]})?.values ?? []).filter(row => row.metric === metric)},
    vconcat: (spec.vconcat as {title?: {text?: string}}[] | undefined)?.filter(row => row.title?.text === metric)};
}
