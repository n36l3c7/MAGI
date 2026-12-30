import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { statusHistoryApi } from '../../api/live';
import type { StatusEvent } from '../../api/types';
import {
  Button,
  Card,
  ContextMenu,
  Select,
  Skeleton,
  StatusLabel,
  useContextMenu,
  useToast,
  type MenuItem,
} from '../../components';
import { dictionary, t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { MODULE_IDS } from '../shell/useSystemStatus';
import { levelWord, type ProviderCell } from './board';
import styles from './StatusPage.module.css';

const LIMIT = 100;
const REFRESH_MS = 30_000;

type Filter = 'all' | StatusEvent['module'];

function detailText(detail: string): string {
  if (detail === 'No longer checked') return t('status.history.noLongerChecked');
  const reasons: Record<string, string> = dictionary.status.reasons;
  return Object.hasOwn(reasons, detail) ? reasons[detail]! : detail;
}

/** The changes of state the server recorded, newest first, for whoever gets the details. */
export function HistoryPanel({ providers }: { providers: readonly ProviderCell[] }) {
  const [module, setModule] = useState<Filter>('all');
  const toast = useToast();
  const menu = useContextMenu<StatusEvent>();
  const history = useQuery({
    queryKey: queryKeys.statusHistory(module),
    queryFn: ({ signal }) =>
      statusHistoryApi.list({ limit: LIMIT, ...(module === 'all' ? {} : { module }) }, { signal }),
    refetchInterval: REFRESH_MS,
    retry: false,
  });

  const checkName = (event: StatusEvent) => {
    if (event.check_name === 'module') return t('status.history.module');
    const id = event.check_name.replace(/^provider:/, '');
    return t('status.history.provider', { name: providers.find((p) => p.id === id)?.name ?? id });
  };

  const line = (event: StatusEvent) =>
    [
      formatDateTime(event.at),
      t(`modules.${event.module}`),
      checkName(event),
      `${event.from_state ? levelWord(event.from_state) : t('status.history.first')} ${t('status.history.to')} ${levelWord(event.to_state)}`,
      detailText(event.detail),
    ]
      .filter(Boolean)
      .join(' · ');

  const copy = async (event: StatusEvent) => {
    try {
      await navigator.clipboard.writeText(line(event));
      toast.show(t('status.history.copied'));
    } catch {
      toast.show(t('status.history.copyFailed'));
    }
  };

  const items = (event: StatusEvent): MenuItem[] => [
    module === event.module
      ? {
          id: 'all',
          label: t('status.history.showAll'),
          onSelect: () => setModule('all'),
        }
      : {
          id: 'only',
          label: t('status.history.only', { module: t(`modules.${event.module}`) }),
          onSelect: () => setModule(event.module),
        },
    {
      id: 'copy',
      label: t('status.history.copy'),
      onSelect: () => void copy(event),
    },
  ];

  return (
    <Card title={t('status.history.title')} headingLevel={2} className={styles.history}>
      <div className={styles.historyBar}>
        <Select
          label={t('status.history.filter')}
          value={module}
          onChange={(event) => setModule(event.target.value as Filter)}
          options={[
            { value: 'all', label: t('status.history.all') },
            ...MODULE_IDS.map((id) => ({ value: id, label: t(`modules.${id}`) })),
          ]}
        />
        {history.data ? (
          <span className={styles.note}>
            {t('status.history.count', {
              shown: history.data.items.length,
              total: history.data.total,
            })}
          </span>
        ) : null}
      </div>
      {history.isPending ? (
        <Skeleton />
      ) : history.isError ? (
        <div role="alert">
          <p>{t('status.history.loadFailed')}</p>
          <Button onClick={() => void history.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : history.data.items.length === 0 ? (
        <p className={styles.note}>{t('status.history.empty')}</p>
      ) : (
        <ol className={styles.events} aria-label={t('status.history.list')}>
          {history.data.items.map((event) => (
            <li
              key={event.id}
              className={styles.event}
              // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- focusable so Shift+F10 opens the menu
              tabIndex={0}
              {...menu.bind(event)}
            >
              <time dateTime={event.at}>{formatDateTime(event.at)}</time>
              <strong>{t(`modules.${event.module}`)}</strong>
              <span>{checkName(event)}</span>
              {event.from_state ? (
                <StatusLabel status={event.from_state} />
              ) : (
                <span className={styles.note}>{t('status.history.first')}</span>
              )}
              <span aria-hidden="true">→</span>
              <span className="sr-only">{t('status.history.to')}</span>
              <StatusLabel status={event.to_state} />
              <span className={styles.note}>{detailText(event.detail)}</span>
            </li>
          ))}
        </ol>
      )}
      <ContextMenu menu={menu} items={items} label={t('status.history.menu')} />
    </Card>
  );
}
