import { useQuery } from '@tanstack/react-query';
import { usePermissions } from '../../api/auth';
import { usageApi } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { auditApi, collectionsApi } from '../../api/resources';
import { PERMISSIONS, TLP_LEVELS, type SystemStatusResponse } from '../../api/types';
import { t } from '../../i18n';
import { formatDateTime, formatNumber } from '../../lib/format';
import { currentMonth, formatCost } from '../governance/usageFormat';
import { useTlpPolicy } from '../resources/tlp';
import { actionLabel } from '../team/actionLabels';
import type { ReadBlock } from './consoleLayout';
import { readMelchior } from './details';

const EVENT_COUNT = 5;

/** What the console reads besides the status: each query only when the role allows it. */
export function useConsoleData() {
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
  return {
    collections: collections.data?.filter((c) => !c.archived_at),
    tlp: tlp.data,
    usage: usage.data,
    events: events.data?.items,
  };
}

export type ConsoleData = ReturnType<typeof useConsoleData>;

/**
 * The read-outs beside the triad, only for what the payloads really say: instance and TLP
 * policy on the left, month usage and last events on the right.
 */
export function readBlocks(
  status: SystemStatusResponse | undefined,
  { tlp, usage, events }: ConsoleData,
): { left: ReadBlock[]; right: ReadBlock[] } {
  const left: ReadBlock[] = [];
  const right: ReadBlock[] = [];
  const row = (label: string, value: string) => ({ id: label, label, value });
  if (status) {
    const melchior = readMelchior(status.melchior.details);
    const rows = [];
    if (melchior.model) rows.push(row(t('status.console.embedding'), melchior.model));
    if (melchior.ready !== null && melchior.total !== null) {
      rows.push(
        row(
          t('status.console.documents'),
          t('status.console.documentsValue', {
            ready: formatNumber(melchior.ready),
            total: formatNumber(melchior.total),
          }),
        ),
      );
    }
    if (melchior.error !== null) {
      rows.push(row(t('status.console.errors'), formatNumber(melchior.error)));
    }
    if (rows.length > 0) {
      left.push({ id: 'instance', title: t('status.console.instanceTitle'), rows });
    }
  }
  if (tlp) {
    left.push({
      id: 'tlp',
      title: t('status.console.tlp'),
      rows: TLP_LEVELS.filter((level) => tlp[level]).map((level) =>
        row(`TLP:${level.toUpperCase().replace('_', '+')}`, t(`governance.tlp.${tlp[level]}`)),
      ),
    });
  }
  if (usage) {
    right.push({
      id: 'usage',
      title: t('status.console.usage'),
      rows: [
        row(t('status.console.answers'), formatNumber(usage.totals.answers)),
        row(t('status.console.tokensIn'), formatNumber(usage.totals.input_tokens)),
        row(t('status.console.tokensOut'), formatNumber(usage.totals.output_tokens)),
        row(t('status.console.cost'), formatCost(usage.totals.cost, usage.currency)),
      ],
    });
  }
  if (events && events.length > 0) {
    right.push({
      id: 'events',
      title: t('status.console.events'),
      list: true,
      rows: events.map((event) => ({
        id: event.id,
        label: [formatDateTime(event.at), event.actor_username].filter(Boolean).join(' · '),
        value: actionLabel(event.action),
      })),
    });
  }
  return { left, right };
}
