import type { AnalysisOptions, Capabilities, ModelSettings, ModelSettingsResult, ModelSettingsUpdate, CFBGameRosterPlayer, CFBRecordedPlay, CFBTeamContext, DatasetManifest, Evidence, Investigation, InvestigationRequest, InvestigationSummary, NBAGamePlays, PlayerOption, SportOption, TeamOption } from './types';

let progressTransport: 'stream' | 'poll' = 'stream';
const pendingKey = 'sports-analyst:pending-job:v1';
type PendingJob = { id: string; kind: 'sync' | 'investigation' };

export function pendingJob(): PendingJob | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(pendingKey) || 'null');
    return value && typeof value.id === 'string' && ['sync', 'investigation'].includes(value.kind) ? value : null;
  } catch { return null; }
}

export function pollingStream(job: PendingJob, timeoutSeconds?: number): EventStreamResponse {
  try { sessionStorage.setItem(pendingKey, JSON.stringify(job)); } catch { /* Optional storage. */ }
  const encoder = new TextEncoder();
  let stopped = false;
  return {
    investigationId: job.kind === 'investigation' ? job.id : undefined,
    jobId: job.kind === 'sync' ? job.id : undefined,
    timeoutSeconds,
    body: new ReadableStream<Uint8Array>({
      async start(controller) {
        let delay = 1000;
        const deadline = Date.now() + 6 * 60 * 60_000;
        while (!stopped && Date.now() < deadline) {
          try {
            const path = job.kind === 'sync' ? 'dataset-jobs' : 'investigations';
            const status = await json<{stage: string; message: string; progress: number}>(`/api/${path}/${encodeURIComponent(job.id)}/status`);
            if (stopped) return;
            controller.enqueue(encoder.encode(`data: ${JSON.stringify(status)}\n\n`));
            if (['complete', 'failed', 'cancelled'].includes(status.stage)) {
              try { sessionStorage.removeItem(pendingKey); } catch { /* Optional storage. */ }
              controller.close();
              return;
            }
          } catch { /* A transient outage does not resubmit work. */ }
          await new Promise(resolve => setTimeout(resolve, delay));
          delay = Math.min(job.kind === 'sync' ? 2000 : 5000, delay * 1.5);
        }
        if (!stopped) controller.error(new Error('Progress polling timed out; refresh to resume this job.'));
      },
      cancel() { stopped = true; }
    })
  };
}

function requestLabel(url: string): string {
  if (url.includes('/capabilities')) return 'Analysis settings';
  if (url.includes('/model-settings')) return 'AI model connection check';
  if (url.endsWith('/sports')) return 'Available sports';
  if (url.includes('/options')) return 'Season and analysis options';
  if (url.includes('/players')) return 'Player search';
  if (/\/investigations(?:\?|$)/.test(url)) return 'Investigation history';
  if (/\/datasets(?:\?|$)/.test(url)) return 'Downloaded data catalog';
  return 'Server request';
}

// The deadline covers both the connection and reading the response body.
async function boundedRequest<T>(url: string, init: RequestInit | undefined, read: (response: Response) => Promise<T>, timeoutMs = 30_000): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  init?.signal?.addEventListener('abort', abort, {once: true});
  if (init?.signal?.aborted) abort();
  let timer: ReturnType<typeof setTimeout>;
  try {
    return await Promise.race([
      (async () => {
        const response = await fetch(url, {...init, signal: controller.signal});
        if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || response.statusText);
        return read(response);
      })(),
      new Promise<never>((_, reject) => {
        timer = setTimeout(() => {
          reject(new Error(`${requestLabel(url)} timed out after ${timeoutMs / 1000} seconds. Please try again.`));
          controller.abort();
        }, timeoutMs);
      })
    ]);
  } finally {
    clearTimeout(timer!);
    init?.signal?.removeEventListener('abort', abort);
  }
}

async function json<T>(url: string, init?: RequestInit): Promise<T> {
  return boundedRequest(url, init, response => response.json() as Promise<T>);
}

async function empty(url: string, init?: RequestInit): Promise<void> {
  await boundedRequest(url, init, async () => undefined);
}

export interface EventStreamResponse {
  body: ReadableStream<Uint8Array>;
  investigationId?: string;
  jobId?: string;
  timeoutSeconds?: number;
}

async function eventStream(url: string, init: RequestInit, label: string): Promise<EventStreamResponse> {
  if (progressTransport === 'poll') {
    const endpoint = url.replace(/\/sync-stream$/, '/sync').replace(/\/stream$/, '');
    const queued = await json<{job_id?: string; investigation_id?: string; timeout_seconds?: number}>(endpoint, init);
    const id = queued.job_id || queued.investigation_id;
    if (!id) throw new Error('The server did not return a job identifier.');
    return pollingStream({id, kind: queued.job_id ? 'sync' : 'investigation'}, queued.timeout_seconds);
  }
  const response = await fetch(url, init);
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || response.statusText);
  if (!response.body) throw new Error(`${label} progress streaming is not supported by this browser.`);
  return {
    body: response.body,
    investigationId: response.headers.get('x-investigation-id') || undefined,
    jobId: response.headers.get('x-job-id') || undefined,
    timeoutSeconds: Number(response.headers.get('x-job-timeout-seconds')) || undefined
  };
}

export const api = {
  ready: async () => {
    try {
      return await boundedRequest('/api/health', undefined, async () => true, 5_000);
    } catch {
      return false;
    }
  },
  capabilities: async () => {
    const result = await json<Capabilities>('/api/capabilities');
    progressTransport = result.job_progress_transport ?? 'stream';
    return result;
  },
  modelSettings: () => json<ModelSettings>('/api/model-settings'),
  // The backend makes a small request to each model before applying; allow for a slow first answer.
  saveModelSettings: (update: ModelSettingsUpdate) => boundedRequest('/api/model-settings', {
    method: 'PUT', headers: {'content-type': 'application/json'}, body: JSON.stringify(update)
  }, response => response.json() as Promise<ModelSettingsResult>, 90_000),
  sports: () => json<SportOption[]>('/api/sports'),
  analysisOptions: (sport = 'nfl', competition?: string) => json<AnalysisOptions>(`/api/sports/${sport}/options${competition ? `?competition=${encodeURIComponent(competition)}` : ''}`),
  players: (sport: string, query = '', competition?: string, teamId?: string, season?: number) => json<PlayerOption[]>(`/api/sports/${sport}/players?query=${encodeURIComponent(query)}${competition ? `&competition=${encodeURIComponent(competition)}` : ''}${teamId ? `&team_id=${encodeURIComponent(teamId)}` : ''}${season ? `&season=${season}` : ''}`),
  cfbCatalog: (season?: number, subdivision?: string, conferenceId?: string) => json<{
    seasons?: number[]; subdivisions?: Array<{value: string; label: string}>; conferences: TeamOption[]; teams: TeamOption[]; cached: boolean;
  }>(`/api/sports/cfb/catalog?${new URLSearchParams({...season ? {season: String(season)} : {}, ...subdivision ? {subdivision} : {}, ...conferenceId ? {conference_id: conferenceId} : {}})}`),
  cfbPlayerSeasons: (id: string) => json<{seasons: number[]}>(`/api/sports/cfb/players/${encodeURIComponent(id)}/seasons`),
  nflPlays: (investigation: string, evidence: string) => json<{
    plays: Evidence[]; coverage: string; message?: string; retryable?: boolean;
  }>(`/api/investigations/${encodeURIComponent(investigation)}/evidence/${encodeURIComponent(evidence)}/plays`, {method: 'POST'}),
  nbaPlays: (investigation: string, evidence: string) => json<NBAGamePlays>(
    `/api/investigations/${encodeURIComponent(investigation)}/evidence/${encodeURIComponent(evidence)}/plays`, {method: 'POST'}),
  cfbPlays: (investigation: string, evidence: string) => json<{
    plays: CFBRecordedPlay[]; teams?: CFBTeamContext[]; game_roster?: CFBGameRosterPlayer[];
    coverage: string; message?: string;
  }>(`/api/investigations/${encodeURIComponent(investigation)}/evidence/${encodeURIComponent(evidence)}/plays`, {method: 'POST'}),
  datasets: (sport?: string) => json<DatasetManifest[]>(sport
    ? `/api/datasets?sport=${sport}${sport === 'soccer' ? '&include_providers=true' : ''}` : '/api/datasets'),
  clearDatasets: (sport: string, competition?: string, token?: string) => json<{deleted_packages: number}>(`/api/datasets/${sport}`, {
    method: 'DELETE', headers: {'content-type': 'application/json', ...(token ? {'X-Data-Admin-Token': token} : {})},
    body: JSON.stringify({competition, confirmation: 'CLEAR DOWNLOADED DATA'})
  }),
  investigations: (limit?: number, offset = 0, sport?: string) => {
    const params = new URLSearchParams();
    if (limit != null) { params.set('limit', String(limit)); params.set('offset', String(offset)); }
    if (sport) params.set('sport', sport);
    const query = params.toString();
    return json<InvestigationSummary[]>(`/api/investigations${query ? `?${query}` : ''}`);
  },
  investigation: (id: string) => json<Investigation>(`/api/investigations/${id}`),
  investigationStatus: (id: string) => json<{ stage: string; message: string; progress: number }>(
    `/api/investigations/${id}/status`
  ),
  datasetJobStatus: (id: string) => json<{ stage: string; message: string; progress: number }>(
    `/api/dataset-jobs/${id}/status`
  ),
  investigationThread: (id: string) => json<Investigation[]>(`/api/investigations/${id}/thread`),
  cancelInvestigation: (id: string) => json<{ cancelled: boolean }>(`/api/investigations/${id}/cancel`, {method: 'POST'}),
  deleteInvestigation: (id: string) => empty(`/api/investigations/${id}`, { method: 'DELETE' }),
  evidence: (id: string, evidence: string) => json(`/api/investigations/${id}/evidence/${evidence}`),
  evidenceBatch: (id: string, evidenceIds: string[]) => json<Evidence[]>(`/api/investigations/${id}/evidence/batch`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ evidence_ids: evidenceIds })
  }),
  sync: (sport: string, seasons: number[], datasets: string[], competition?: string) => json<{ job_id: string; timeout_seconds: number }>(`/api/datasets/${sport}/sync`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ seasons, datasets, competition })
  }),
  downloadCatalog: (sport: string, season: number, competition?: string) => json<import('./types').DownloadCatalog>(
    `/api/sports/${sport}/download-catalog?season=${season}${competition ? `&competition=${encodeURIComponent(competition)}` : ''}`),
  syncStream: (sport: string, seasons: number[], datasets: string[], competition?: string, teamIds?: string[], cfbScope?: {subdivision?: string; conference_id?: string; division_id?: string}) =>
    eventStream(`/api/datasets/${sport}/sync-stream`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ seasons, datasets, competition, ...(teamIds ? {team_ids: teamIds} : {}), ...cfbScope })
    }, 'Dataset'),
  investigate: (request: InvestigationRequest) =>
    json<{ investigation_id: string }>('/api/investigations', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(request)
    }),
  investigateStream: (request: InvestigationRequest) =>
    eventStream('/api/investigations/stream', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(request)
    }, 'Investigation'),
  followUp: (id: string, question: string) => json<{ investigation_id: string }>(`/api/investigations/${id}/follow-ups`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ question })
  }),
  followUpStream: (id: string, question: string) => eventStream(`/api/investigations/${id}/follow-ups/stream`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ question })
  }, 'Follow-up')
};
