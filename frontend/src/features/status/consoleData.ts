import { useQuery } from '@tanstack/react-query';
import { usePermissions } from '../../api/auth';
import { usageApi } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { statusHistoryApi } from '../../api/live';
import { auditApi, collectionsApi } from '../../api/resources';
import { PERMISSIONS, TLP_LEVELS, type SystemStatusResponse } from '../../api/types';
import { t } from '../../i18n';
import { formatBytes, formatDateTime, formatNumber } from '../../lib/format';
import { currentMonth, formatCost } from '../governance/usageFormat';
import { useTlpPolicy } from '../resources/tlp';
import { actionLabel } from '../team/actionLabels';
import { MODULE_IDS } from '../shell/useSystemStatus';
import { formatClock, levelWord, providersFromDetails } from './board';
import type { ReadBlock } from './consoleLayout';
import { readCasper, readMelchior, readRuntime, readUptime, UPTIME_PERIODS } from './details';
import { formatAge, rerankStateText, uptimeParts } from './labels';

/** Enough rows to fill the columns of a wide screen; the drawing keeps those that fit. */
const EVENT_COUNT = 20;

/** What the console reads besides the status: each query only when the role allows it. */
export function useConsoleData(detailed = false) {
  const { has, hasAny } = usePermissions();
  const collections = useQuery({
    queryKey: queryKeys.collections,
    queryFn: ({ signal }) => collectionsApi.list({ signal }),
    enabled: hasAny([
      PERMISSIONS.sessionsUse,
      PERMISSIONS.documentsReadShared,
      PERMISSIONS.collectionsManage,
    ]),
    retry: false,
  });
  const tlp = useTlpPolicy();
  const month = { ...currentMonth(), group: 'provider' as const };
  const usage = useQuery({
    queryKey: queryKeys.usage(month),
    queryFn: ({ signal }) => usageApi.all(month, { signal }),
    enabled: has(PERMISSIONS.usageRead),
    retry: false,
  });
  const events = useQuery({
    queryKey: queryKeys.audit({ limit: EVENT_COUNT }),
    queryFn: ({ signal }) => auditApi.list({ limit: EVENT_COUNT }, { signal }),
    enabled: has(PERMISSIONS.auditRead),
    retry: false,
  });
  // The changes of state go to whoever gets the status details.
  const history = useQuery({
    queryKey: ['status', 'history', 'console'],
    queryFn: ({ signal }) => statusHistoryApi.list({ limit: EVENT_COUNT }, { signal }),
    enabled: detailed,
    retry: false,
  });
  return {
    history: detailed ? history.data?.items : undefined,
    collections: collections.data?.filter((c) => !c.archived_at),
    tlp: tlp.data,
    usage: usage.data,
    events: events.data?.items,
  };
}

export type ConsoleData = ReturnType<typeof useConsoleData>;

/** Priority of each read-out: what finds no room on the screen is the lowest. */
const PRIORITY = {
  instance: 100,
  uptime24h: 90,
  tlp: 80,
  queue: 75,
  system: 70,
  usage: 65,
  providers: 60,
  uptime7d: 45,
  uptime30d: 40,
  process: 35,
  history: 30,
  events: 20,
} as const;

type Row = ReadBlock['rows'][number];

const row = (label: string, value: string, extra: Partial<Row> = {}): Row => ({
  id: label,
  label,
  value,
  ...extra,
});

function block(
  id: keyof typeof PRIORITY,
  side: 'left' | 'right',
  title: string,
  rows: Row[],
  list = false,
): ReadBlock[] {
  return rows.length > 0
    ? [{ id, side, title, rows, priority: PRIORITY[id], ...(list ? { list } : {}) }]
    : [];
}

function instanceRows(status: SystemStatusResponse): Row[] {
  const melchior = readMelchior(status.melchior.details);
  const rows: Row[] = [];
  if (melchior.model) {
    rows.push(
      row(t('status.console.embedding'), melchior.model, {
        short: { value: melchior.model.replace(/^multilingual-/, '') },
      }),
    );
  }
  if (melchior.ready !== null && melchior.total !== null) {
    rows.push(
      row(
        t('status.console.documents'),
        t('status.console.documentsValue', {
          ready: formatNumber(melchior.ready),
          total: formatNumber(melchior.total),
        }),
        {
          short: {
            label: t('status.console.documentsShort'),
            value: `${formatNumber(melchior.ready)}/${formatNumber(melchior.total)}`,
          },
        },
      ),
    );
  }
  if (melchior.error !== null) {
    rows.push(
      row(t('status.console.errors'), formatNumber(melchior.error), {
        short: { label: t('status.console.errorsShort') },
      }),
    );
  }
  if (melchior.reranker) {
    rows.push(
      row(t('status.console.reranker'), rerankStateText(melchior.reranker.state), {
        short: { label: t('status.console.rerankerShort') },
        optional: true,
      }),
    );
  }
  const answering = readRuntime(status.casper.details).answersInProgress;
  if (answering !== null) {
    rows.push(
      row(t('status.console.answering'), formatNumber(answering), {
        short: { label: t('status.console.answeringShort') },
        optional: true,
      }),
    );
  }
  return rows;
}

/** The API processes, as the status with details says them. */
export function processRows(status: SystemStatusResponse): Row[] {
  const rows: Row[] = [];
  if (status.instance_id) {
    const id = status.instance_id;
    rows.push(row(t('status.console.instanceId'), id.slice(0, 8)));
  }
  if (typeof status.processes === 'number') {
    rows.push(row(t('status.console.processes'), formatNumber(status.processes)));
  }
  if (typeof status.live_connections === 'number') {
    rows.push(row(t('status.console.connections'), formatNumber(status.live_connections)));
  }
  return rows;
}

function uptimeBlocks(status: SystemStatusResponse): ReadBlock[] {
  return UPTIME_PERIODS.flatMap((period) => {
    const rows = MODULE_IDS.flatMap((id) => {
      const found = readUptime(status[id].details).find((u) => u.period === period);
      if (!found) return [];
      const { main } = uptimeParts(period, found.percent, found.unknownSeconds);
      return [row(t(`modules.${id}`), main)];
    });
    return block(
      `uptime${period}`,
      'left',
      t('status.console.uptime', { period: t(`status.uptime.periods.${period}`) }),
      rows,
    );
  });
}

function queueRows(status: SystemStatusResponse): Row[] {
  const m = readMelchior(status.melchior.details);
  const rows: Row[] = [];
  if (m.pending !== null) {
    rows.push(row(t('status.console.queuePending'), formatNumber(m.pending)));
  }
  if (m.indexing !== null) {
    rows.push(row(t('status.console.queueIndexing'), formatNumber(m.indexing)));
  }
  if (m.oldestPending !== null) {
    rows.push(row(t('status.console.queueOldest'), formatAge(m.oldestPending)));
  }
  if (m.total !== null) {
    rows.push(row(t('status.console.documentsTotal'), formatNumber(m.total)));
  }
  return rows;
}

function systemRows(status: SystemStatusResponse): Row[] {
  const casper = readCasper(status.casper.details);
  const { disk } = readRuntime(status.casper.details);
  const { dimension } = readMelchior(status.melchior.details);
  const rows: Row[] = [];
  if (casper.database) {
    rows.push(
      row(
        t('status.console.database'),
        t(casper.database === 'ok' ? 'status.console.databaseOk' : 'status.console.databaseDown'),
      ),
    );
  }
  if (casper.current) rows.push(row(t('status.console.schema'), casper.current));
  if (casper.head) rows.push(row(t('status.console.schemaHead'), casper.head));
  if (dimension !== null) {
    rows.push(row(t('status.console.dimension'), formatNumber(dimension)));
  }
  if (disk) rows.push(row(t('status.console.disk'), formatBytes(disk.free)));
  return rows;
}

/**
 * The read-outs around the triad, only for what the payloads really say, each with the side
 * it prefers and its priority.
 */
export function readBlocks(
  status: SystemStatusResponse | undefined,
  { tlp, usage, events, history }: ConsoleData,
): ReadBlock[] {
  const blocks: ReadBlock[] = [];
  const providers = providersFromDetails(status?.balthasar.details);
  if (status) {
    blocks.push(
      ...block('instance', 'left', t('status.console.instanceTitle'), instanceRows(status)),
      ...uptimeBlocks(status),
      ...block('process', 'left', t('status.console.processTitle'), processRows(status)),
      ...block('queue', 'right', t('status.console.queue'), queueRows(status)),
      ...block('system', 'right', t('status.console.system'), systemRows(status)),
    );
  }
  blocks.push(
    ...block(
      'providers',
      'right',
      t('status.console.lastChecks'),
      providers.map((p) => ({
        id: p.id,
        label: [p.name, p.word].join(' · '),
        value: [p.checkedAt ? formatClock(p.checkedAt) : null, p.detail]
          .filter(Boolean)
          .join(' · '),
      })),
      true,
    ),
  );
  if (tlp) {
    blocks.push(
      ...block(
        'tlp',
        'left',
        t('status.console.tlp'),
        TLP_LEVELS.filter((level) => tlp[level]).map((level) => {
          const name = level.toUpperCase().replace('_', '+');
          return row(`TLP:${name}`, t(`governance.tlp.${tlp[level]}`), {
            // The title of the block says TLP already.
            short: {
              label: name.replace('+STRICT', '+S'),
              value: t(`status.console.tlpShort.${tlp[level]!}`),
            },
          });
        }),
      ),
    );
  }
  if (usage) {
    blocks.push(
      ...block('usage', 'right', t('status.console.usage'), [
        row(t('status.console.answers'), formatNumber(usage.totals.answers)),
        row(t('status.console.tokensIn'), formatNumber(usage.totals.input_tokens), {
          short: { label: t('status.console.tokensInShort') },
        }),
        row(t('status.console.tokensOut'), formatNumber(usage.totals.output_tokens), {
          short: { label: t('status.console.tokensOutShort') },
        }),
        row(t('status.console.cost'), formatCost(usage.totals.cost, usage.currency)),
      ]),
    );
  }
  blocks.push(
    ...block(
      'history',
      'left',
      t('status.console.history'),
      (history ?? []).map((event) => {
        const check = event.check_name.replace(/^provider:/, '');
        const name =
          event.check_name === 'module'
            ? t(`modules.${event.module}`)
            : (providers.find((p) => p.id === check)?.name ?? check);
        return {
          id: String(event.id),
          label: `${formatDateTime(event.at)} · ${name}`,
          value: `${event.from_state ? levelWord(event.from_state) : t('status.history.first')} → ${levelWord(event.to_state)}`,
        };
      }),
      true,
    ),
    ...block(
      'events',
      'right',
      t('status.console.events'),
      (events ?? []).map((event) => ({
        id: event.id,
        label: [formatDateTime(event.at), event.actor_username].filter(Boolean).join(' · '),
        value: actionLabel(event.action),
      })),
      true,
    ),
  );
  return blocks;
}
