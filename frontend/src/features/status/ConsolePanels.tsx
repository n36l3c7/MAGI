import { useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { usePermissions } from '../../api/auth';
import { usageApi } from '../../api/governance';
import { queryKeys } from '../../api/keys';
import { auditApi, collectionsApi } from '../../api/resources';
import { PERMISSIONS, TLP_LEVELS, type SystemStatusResponse } from '../../api/types';
import { Card, KeyValue, type KeyValueItem } from '../../components';
import { t } from '../../i18n';
import { formatDateTime, formatNumber } from '../../lib/format';
import { currentMonth, formatCost } from '../governance/usageFormat';
import { useTlpPolicy } from '../resources/tlp';
import { actionLabel } from '../team/actionLabels';
import { formatClock } from './board';
import styles from './ConsolePage.module.css';
import { readCasper, readMelchior } from './details';
import { Honeycomb } from './Honeycomb';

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

/** Version, embedding and documents, only for what the payload really says. */
export function instanceItems(data: SystemStatusResponse | undefined): KeyValueItem[] {
  if (!data) return [];
  const casper = readCasper(data.casper.details);
  const melchior = readMelchior(data.melchior.details);
  const items: KeyValueItem[] = [];
  if (casper.version)
    items.push({ label: t('status.console.versionLabel'), value: casper.version });
  if (melchior.model) items.push({ label: t('status.console.embedding'), value: melchior.model });
  if (melchior.ready !== null && melchior.total !== null) {
    items.push({
      label: t('status.console.documents'),
      value: t('status.console.documentsValue', {
        ready: formatNumber(melchior.ready),
        total: formatNumber(melchior.total),
      }),
    });
  }
  if (melchior.error !== null) {
    items.push({ label: t('status.console.errors'), value: formatNumber(melchior.error) });
  }
  items.push({ label: t('status.board.readCheck'), value: formatClock(data.checked_at) });
  return items;
}

/** The right column blocks after the providers, numbered from `first`. */
export function ConsoleDataPanels({
  data,
  first,
}: {
  data: ReturnType<typeof useConsoleData>;
  first: number;
}) {
  const blocks: {
    id: string;
    title: string;
    content: ReactNode;
    className?: string | undefined;
  }[] = [];
  const { collections, tlp, usage, events } = data;
  if (collections && collections.length > 0) {
    blocks.push({
      id: 'collections',
      title: t('status.console.collections'),
      content: (
        <Honeycomb
          label={t('status.console.collections')}
          cells={collections.map((c) => ({
            id: c.id,
            name: c.name,
            detail: t('status.console.documentCount', { count: c.document_count }),
            tone: 'data',
            props: { title: c.name, 'data-collection': c.id },
          }))}
        />
      ),
    });
  }
  if (tlp) {
    blocks.push({
      id: 'tlp',
      title: t('status.console.tlp'),
      content: (
        <KeyValue
          items={TLP_LEVELS.filter((level) => tlp[level]).map((level) => ({
            label: `TLP:${level.toUpperCase().replace('_', '+')}`,
            value: t(`governance.tlp.${tlp[level]}`),
          }))}
        />
      ),
    });
  }
  if (usage) {
    blocks.push({
      id: 'usage',
      title: t('status.console.usage'),
      content: (
        <KeyValue
          items={[
            { label: t('status.console.answers'), value: formatNumber(usage.totals.answers) },
            { label: t('status.console.tokensIn'), value: formatNumber(usage.totals.input_tokens) },
            {
              label: t('status.console.tokensOut'),
              value: formatNumber(usage.totals.output_tokens),
            },
            {
              label: t('status.console.cost'),
              value: formatCost(usage.totals.cost, usage.currency),
            },
          ]}
        />
      ),
    });
  }
  if (events && events.length > 0) {
    blocks.push({
      id: 'events',
      title: t('status.console.events'),
      className: styles.eventsCard,
      content: (
        <ul className={styles.events}>
          {events.map((event) => (
            <li key={event.id}>
              <span className={styles.when}>
                {formatDateTime(event.at)}
                {event.actor_username ? ` · ${event.actor_username}` : ''}
              </span>
              <span title={event.action}>{actionLabel(event.action)}</span>
            </li>
          ))}
        </ul>
      ),
    });
  }
  return (
    <>
      {blocks.map((block, i) => (
        <Card
          key={block.id}
          title={block.title}
          index={first + i}
          headingLevel={2}
          {...(block.className ? { className: block.className } : {})}
        >
          {block.content}
        </Card>
      ))}
    </>
  );
}
