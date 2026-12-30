/** Pure helpers behind the Stato board and the console view: one model from GET /status. */
import type { HealthLabel, Provider, SystemStatusResponse } from '../../api/types';
import { statusText, type StatusLevel } from '../../components';
import { locale, t } from '../../i18n';
import { formatNumber } from '../../lib/format';
import { MODULE_IDS, type ModuleId } from '../shell/useSystemStatus';
import { readBalthasar, readCasper, readMelchior, readUptime } from './details';
import { reasonText, uptimeParts } from './labels';

export type QueryState = 'pending' | 'error' | 'success';

/** Colour class of a level, resolved by the CSS modules to the three status tokens. */
export const LEVEL_CLASS: Readonly<Record<StatusLevel, 'ok' | 'degraded' | 'down' | 'unknown'>> = {
  operational: 'ok',
  degraded: 'degraded',
  down: 'down',
  unknown: 'unknown',
};

/** The written word of a level ("Operativo", "Degradato", "Fermo", "Sconosciuto"). */
export const levelWord = (level: StatusLevel): string => statusText(level);

const SEVERITY: Readonly<Record<StatusLevel, number>> = {
  down: 3,
  degraded: 2,
  unknown: 1,
  operational: 0,
};

export const severity = (level: StatusLevel): number => SEVERITY[level];

export interface Verdict {
  level: StatusLevel;
  /** Modules that are operational. */
  operational: number;
  total: number;
  /** "System degraded", "Status not available"... */
  title: string;
  /** "2 su 3 operativi"; null when there is no answer. */
  count: string | null;
}

/** The system verdict in words, from the payload (or none while it is missing). */
export function computeVerdict(data: SystemStatusResponse | undefined): Verdict {
  if (!data) {
    return {
      level: 'unknown',
      operational: 0,
      total: MODULE_IDS.length,
      title: t('status.verdict.unknown'),
      count: null,
    };
  }
  const operational = MODULE_IDS.filter((id) => data[id].status === 'operational').length;
  return {
    level: data.verdict,
    operational,
    total: MODULE_IDS.length,
    title: t(`status.verdict.${data.verdict}`),
    count: t('status.board.countOf', { count: operational }),
  };
}

export interface ProviderCell {
  id: string;
  name: string;
  level: StatusLevel;
  word: string;
  configured: boolean;
  /** Written detail of the last check, when there is one. */
  detail: string;
  checkedAt: string | null;
}

const HEALTH_LEVEL: Readonly<Record<string, StatusLevel>> = {
  ok: 'operational',
  degraded: 'degraded',
  down: 'down',
  unknown: 'unknown',
};

function providerCell(
  id: string,
  name: string,
  health: HealthLabel | string,
  configured: boolean,
  detail: string,
  checkedAt: string | null,
): ProviderCell {
  const unconfigured = !configured || health === 'unconfigured';
  const level = unconfigured ? 'unknown' : (HEALTH_LEVEL[health] ?? 'unknown');
  return {
    id,
    name,
    level,
    word: unconfigured ? t('status.provider.unconfigured') : levelWord(level),
    configured: !unconfigured,
    detail,
    checkedAt,
  };
}

/** Providers from the status details (holders of providers/settings management). */
export function providersFromDetails(
  details: Record<string, unknown> | null | undefined,
): ProviderCell[] {
  return readBalthasar(details ?? null).map((row) =>
    providerCell(row.id, row.name, row.status, row.configured, row.detail, row.checkedAt),
  );
}

/** Providers from `GET /providers`, for members who cannot read the status details. */
export function providersFromList(list: readonly Provider[] | undefined): ProviderCell[] {
  return (list ?? [])
    .filter((p) => p.enabled)
    .map((p) =>
      providerCell(
        p.id,
        p.display_name,
        p.health.status,
        p.configured,
        p.health.detail,
        p.health.checked_at ?? null,
      ),
    );
}

export interface ModuleView {
  id: ModuleId;
  name: string;
  role: string;
  level: StatusLevel;
  word: string;
  /** The written reason, localised; null when no answer is available. */
  reason: string | null;
  /** Up to two short facts that come from the payload. */
  facts: string[];
  /** "24h 99,9%", when the payload has the uptime. */
  uptime: string | null;
}

function casperFacts(details: Record<string, unknown> | null): string[] {
  const d = readCasper(details);
  const facts: string[] = [];
  if (d.database === 'ok') facts.push(t('status.facts.databaseOk'));
  else if (d.database) facts.push(t('status.facts.databaseDown'));
  if (d.upToDate === true) facts.push(t('status.facts.migrationsOk'));
  else if (d.upToDate === false) facts.push(t('status.facts.migrationsBehind'));
  else if (d.version) facts.push(t('status.facts.versionIs', { version: d.version }));
  return facts.slice(0, 2);
}

const EMBEDDING_FACT: Readonly<Record<string, string>> = {
  loaded: 'status.facts.embeddingLoaded',
  not_loaded: 'status.facts.embeddingNotLoaded',
  mismatch: 'status.facts.embeddingMismatch',
  unavailable: 'status.facts.embeddingUnavailable',
  unrecorded: 'status.facts.embeddingUnrecorded',
};

function melchiorFacts(details: Record<string, unknown> | null): string[] {
  const d = readMelchior(details);
  const facts: string[] = [];
  const key = d.state ? EMBEDDING_FACT[d.state] : undefined;
  if (key) facts.push(t(key as 'status.facts.embeddingLoaded'));
  if (d.hasCounts && d.pending !== null && d.error !== null) {
    facts.push(
      t('status.facts.queueErrors', {
        pending: formatNumber(d.pending),
        errors: formatNumber(d.error),
      }),
    );
  } else if (d.indexerEnabled === false) facts.push(t('status.facts.indexerOff'));
  else if (d.indexerAlive === true) facts.push(t('status.facts.indexerRunning'));
  else if (d.indexerAlive === false) facts.push(t('status.facts.indexerStopped'));
  return facts.slice(0, 2);
}

function balthasarFacts(details: Record<string, unknown> | null): string[] {
  if (!details || !Array.isArray((details as { providers?: unknown }).providers)) return [];
  const cells = providersFromDetails(details);
  if (cells.length === 0) return [t('status.facts.noProviders')];
  const ok = cells.filter((c) => c.level === 'operational').length;
  const facts = [t('status.facts.providersOk', { ok, total: cells.length })];
  const worst = [...cells].sort((a, b) => severity(b.level) - severity(a.level))[0];
  if (worst) facts.push(t('status.facts.providerState', { name: worst.name, state: worst.word }));
  return facts;
}

function uptimeLine(percent: number | null, unknownSeconds: number): string {
  const { main, known } = uptimeParts('24h', percent, unknownSeconds);
  return known
    ? t('status.uptime.lineKnown', { value: main, known })
    : t('status.uptime.line', { value: main });
}

/** The three modules in canonical order. */
export function buildModules(data: SystemStatusResponse | undefined): ModuleView[] {
  return MODULE_IDS.map((id) => {
    const module = data?.[id];
    const level: StatusLevel = module ? module.status : 'unknown';
    const details = module?.details ?? null;
    const facts =
      id === 'casper'
        ? casperFacts(details)
        : id === 'melchior'
          ? melchiorFacts(details)
          : balthasarFacts(details);
    const day = readUptime(details).find((u) => u.period === '24h');
    return {
      id,
      name: t(`modules.${id}`),
      role: t(`status.roles.${id}`),
      level,
      word: levelWord(level),
      reason: module ? reasonText(module.label, module.status) : null,
      facts,
      uptime: day ? uptimeLine(day.percent, day.unknownSeconds) : null,
    };
  });
}

/** Failing modules first (down, then degraded), the others in canonical order. */
export function orderModules(modules: readonly ModuleView[]): ModuleView[] {
  return modules
    .map((module, index) => ({ module, index }))
    .sort((a, b) => {
      const sa = a.module.level === 'down' ? 2 : a.module.level === 'degraded' ? 1 : 0;
      const sb = b.module.level === 'down' ? 2 : b.module.level === 'degraded' ? 1 : 0;
      return sb - sa || a.index - b.index;
    })
    .map((x) => x.module);
}

export const isFailing = (level: StatusLevel): boolean => level === 'down' || level === 'degraded';

export interface Indicator {
  id: string;
  label: string;
  level: StatusLevel;
  word: string;
  /** 0..1 length of the bar: full when operational, half when degraded, short when down. */
  fill: number;
  /** Higher stays longer when the drawing has no room for every check. */
  priority: number;
}

const BAR_FILL: Readonly<Record<StatusLevel, number>> = {
  operational: 1,
  degraded: 0.55,
  down: 0.14,
  unknown: 0,
};

const PENDING_TOO_OLD_SECONDS = 900;

/** How much each check matters; a failing one always comes before any healthy one. */
const PRIORITY: Readonly<Record<string, number>> = {
  casper: 100,
  melchior: 99,
  balthasar: 98,
  database: 97,
  embedding: 90,
  provider: 80,
  indexer: 70,
  migrations: 60,
  queue: 50,
  errors: 40,
  reranker: 30,
};

function indicator(id: string, label: string, level: StatusLevel): Indicator {
  const base = PRIORITY[id.startsWith('provider-') ? 'provider' : id] ?? 0;
  const priority = base + (isFailing(level) ? SEVERITY[level] * 1000 : 0);
  return { id, label, level, word: levelWord(level), fill: BAR_FILL[level], priority };
}

/**
 * One indicator per real check the payload exposes. Without details (members who cannot manage
 * providers or settings) only the three module verdicts exist; with details there is one per
 * check (database, migrations, embedding, indexer, queue, documents in error, each provider).
 */
export function buildIndicators(
  data: SystemStatusResponse | undefined,
  providers: readonly ProviderCell[] = [],
): Indicator[] {
  if (!data) return MODULE_IDS.map((id) => indicator(id, t(`status.indicator.${id}`), 'unknown'));
  const detailed = MODULE_IDS.some((id) => data[id].details !== null);
  if (!detailed) {
    const rows = MODULE_IDS.map((id) =>
      indicator(id, t(`status.indicator.${id}`), data[id].status),
    );
    return [...rows, ...providers.map((p) => indicator(`provider-${p.id}`, p.name, p.level))];
  }
  const out: Indicator[] = [];
  const c = readCasper(data.casper.details);
  if (c.database !== null) {
    out.push(
      indicator(
        'database',
        t('status.indicator.database'),
        c.database === 'ok' ? 'operational' : 'down',
      ),
    );
  }
  out.push(
    indicator(
      'migrations',
      t('status.indicator.migrations'),
      c.upToDate === null ? 'unknown' : c.upToDate ? 'operational' : 'degraded',
    ),
  );
  const m = readMelchior(data.melchior.details);
  if (m.state !== null) {
    const level: StatusLevel =
      m.state === 'loaded' || m.state === 'not_loaded'
        ? 'operational'
        : m.state === 'unrecorded'
          ? 'unknown'
          : 'down';
    out.push(indicator('embedding', t('status.indicator.embedding'), level));
  }
  if (m.indexerEnabled !== null || m.indexerAlive !== null) {
    const level: StatusLevel =
      m.indexerEnabled === false ? 'degraded' : m.indexerAlive === false ? 'down' : 'operational';
    out.push(indicator('indexer', t('status.indicator.indexer'), level));
  }
  if (m.hasCounts && m.pending !== null) {
    const level: StatusLevel =
      m.oldestPending !== null && m.oldestPending > PENDING_TOO_OLD_SECONDS
        ? 'degraded'
        : 'operational';
    out.push(indicator('queue', t('status.indicator.queue'), level));
  }
  if (m.hasCounts && m.error !== null) {
    out.push(
      indicator('errors', t('status.indicator.errors'), m.error > 0 ? 'degraded' : 'operational'),
    );
  }
  const rerank = m.reranker?.state;
  if (m.reranker?.enabled && rerank) {
    out.push(
      indicator(
        'reranker',
        t('status.indicator.reranker'),
        rerank === 'unavailable' ? 'degraded' : 'operational',
      ),
    );
  }
  for (const p of providers) out.push(indicator(`provider-${p.id}`, p.name, p.level));
  return out;
}

export interface Failure {
  id: string;
  name: string;
  reason: string;
}

/** The written reasons of every module that is not operational. */
export function buildFailures(modules: readonly ModuleView[]): Failure[] {
  return modules
    .filter((m) => isFailing(m.level) && m.reason)
    .map((m) => ({ id: m.id, name: m.name, reason: m.reason ?? '' }));
}

export interface BoardModel {
  state: 'loading' | 'error' | 'ready';
  verdict: Verdict;
  critical: boolean;
  checkedAt: string | null;
  version: string | null;
  detailed: boolean;
  modules: ModuleView[];
  providers: ProviderCell[];
  indicators: Indicator[];
  failures: Failure[];
}

/** Everything the two drawings and their text alternative need, from one query result. */
export function buildBoard(input: {
  data: SystemStatusResponse | undefined;
  query: QueryState;
  providerList?: readonly Provider[];
}): BoardModel {
  const { data, query } = input;
  const modules = buildModules(data);
  const fromDetails = data?.balthasar.details ? providersFromDetails(data.balthasar.details) : [];
  const providers = fromDetails.length > 0 ? fromDetails : providersFromList(input.providerList);
  return {
    state: data ? 'ready' : query === 'error' ? 'error' : 'loading',
    verdict: computeVerdict(data),
    critical: data?.critical === true,
    checkedAt: data?.checked_at ?? null,
    version: data ? readCasper(data.casper.details).version : null,
    detailed: data?.detailed === true,
    modules,
    providers,
    indicators: buildIndicators(data, providers),
    failures: buildFailures(modules),
  };
}

/** "14:01:22" in the reader's time zone. */
export function formatClock(iso: string | null): string {
  if (!iso) return '--:--:--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--:--:--';
  return d.toLocaleTimeString(locale, { hour12: false });
}

/** Cut a text to `max` characters with an ellipsis, for lines that cannot wrap in a drawing. */
export function clip(text: string, max: number): string {
  return text.length <= max ? text : `${text.slice(0, Math.max(0, max - 1))}…`;
}
