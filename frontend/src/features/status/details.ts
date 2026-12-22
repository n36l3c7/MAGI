/** Defensive readers for the `details` objects of GET /status (shapes: backend `status.py`). */

type Obj = Record<string, unknown>;

const obj = (value: unknown): Obj =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Obj) : {};
const str = (value: unknown): string | null => (typeof value === 'string' ? value : null);
const num = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;
const bool = (value: unknown): boolean | null => (typeof value === 'boolean' ? value : null);

export interface CasperDetails {
  database: string | null;
  version: string | null;
  current: string | null;
  head: string | null;
  upToDate: boolean | null;
}

export function readCasper(details: Obj | null): CasperDetails {
  const d = obj(details);
  const m = obj(d['migrations']);
  return {
    database: str(d['database']),
    version: str(d['version']),
    current: str(m['current']),
    head: str(m['head']),
    upToDate: bool(m['up_to_date']),
  };
}

export interface MelchiorDetails {
  model: string | null;
  dimension: number | null;
  recorded: string | null;
  state: string | null;
  indexerEnabled: boolean | null;
  indexerAlive: boolean | null;
  pending: number | null;
  indexing: number | null;
  oldestPending: number | null;
  total: number | null;
  ready: number | null;
  error: number | null;
  hasCounts: boolean;
  /** The second search stage; null when the server does not send it. */
  reranker: {
    enabled: boolean;
    model: string | null;
    state: string | null;
    note: string | null;
  } | null;
}

export function readMelchior(details: Obj | null): MelchiorDetails {
  const d = obj(details);
  const e = obj(d['embedding']);
  const i = obj(d['indexer']);
  const q = obj(d['queue']);
  const docs = obj(d['documents']);
  return {
    model: str(e['model']),
    dimension: num(e['dimension']),
    recorded: str(e['recorded_model']),
    state: str(e['state']),
    indexerEnabled: bool(i['enabled']),
    indexerAlive: bool(i['alive']),
    pending: num(q['pending']),
    indexing: num(q['indexing']),
    oldestPending: num(q['oldest_pending_age_seconds']),
    total: num(docs['total']),
    ready: num(docs['ready']),
    error: num(docs['error']),
    hasCounts: Object.keys(docs).length > 0,
    reranker:
      'reranker' in d
        ? {
            enabled: obj(d['reranker'])['enabled'] === true,
            model: str(obj(d['reranker'])['model']),
            state: str(obj(d['reranker'])['state']),
            note: str(obj(d['reranker'])['note']),
          }
        : null,
  };
}

export interface ProviderStatusRow {
  id: string;
  name: string;
  kind: string;
  configured: boolean;
  status: string;
  detail: string;
  checkedAt: string | null;
}

export function readBalthasar(details: Obj | null): ProviderStatusRow[] {
  const raw = obj(details)['providers'];
  if (!Array.isArray(raw)) return [];
  return raw.map((entry) => {
    const p = obj(entry);
    return {
      id: str(p['id']) ?? '',
      name: str(p['display_name']) ?? str(p['id']) ?? '',
      kind: str(p['kind']) ?? '',
      configured: p['configured'] === true,
      status: str(p['status']) ?? 'unknown',
      detail: str(p['detail']) ?? '',
      checkedAt: str(p['checked_at']),
    };
  });
}

export const UPTIME_PERIODS = ['24h', '7d', '30d'] as const;
export type UptimePeriod = (typeof UPTIME_PERIODS)[number];

export interface Uptime {
  period: UptimePeriod;
  /** Share of the known time the module was not down; null when nothing is known. */
  percent: number | null;
  unknownSeconds: number;
}

/** `details.uptime` of a module; empty when the server does not send it. */
export function readUptime(details: Obj | null): Uptime[] {
  const all = obj(obj(details)['uptime']);
  return UPTIME_PERIODS.flatMap((period) => {
    if (!(period in all)) return [];
    const window = obj(all[period]);
    return [
      {
        period,
        percent: num(window['percent']),
        unknownSeconds: num(window['unknown_seconds']) ?? 0,
      },
    ];
  });
}

export interface Runtime {
  answersInProgress: number | null;
  disk: { total: number; free: number } | null;
}

export function readRuntime(details: Obj | null): Runtime {
  const d = obj(details);
  const disk = obj(d['disk']);
  const total = num(disk['total_bytes']);
  const free = num(disk['free_bytes']);
  return {
    answersInProgress: num(d['answers_in_progress']),
    disk: total !== null && free !== null ? { total, free } : null,
  };
}
