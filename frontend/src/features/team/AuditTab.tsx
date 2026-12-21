import { useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { queryKeys } from '../../api/keys';
import { auditApi } from '../../api/resources';
import type { AuditEvent, AuditListParams } from '../../api/types';
import {
  Button,
  DataTable,
  FormError,
  Pagination,
  Select,
  Skeleton,
  TextField,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { detailLines } from './auditDetails';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';

const PAGE_SIZE = 25;

interface Filters {
  actor: string;
  action: string;
  targetType: string;
  from: string;
  to: string;
}

const EMPTY: Filters = { actor: '', action: '', targetType: '', from: '', to: '' };

/** `YYYY-MM-DD` in the viewer's time zone, to the start or the end of that local day. */
function dayBound(day: string, end: boolean): string | undefined {
  if (!day) return undefined;
  const date = new Date(`${day}T${end ? '23:59:59.999' : '00:00:00'}`);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

function toParams(filters: Filters, offset: number): AuditListParams {
  const from = dayBound(filters.from, false);
  const to = dayBound(filters.to, true);
  return {
    limit: PAGE_SIZE,
    offset,
    ...(filters.actor.trim() ? { actor: filters.actor.trim() } : {}),
    ...(filters.action ? { action: filters.action } : {}),
    ...(filters.targetType ? { target_type: filters.targetType } : {}),
    ...(from ? { from } : {}),
    ...(to ? { to } : {}),
  };
}

const columns: Column<AuditEvent>[] = [
  {
    key: 'at',
    header: t('team.audit.columns.at'),
    render: (e) => formatDateTime(e.at),
  },
  {
    key: 'actor',
    header: t('team.audit.columns.actor'),
    render: (e) => e.actor_username ?? t('team.audit.system'),
  },
  {
    key: 'action',
    header: t('team.audit.columns.action'),
    mono: true,
    render: (e) => e.action,
  },
  {
    key: 'target',
    header: t('team.audit.columns.target'),
    mono: true,
    render: (e) => (e.target_id ? `${e.target_type} ${e.target_id}` : e.target_type),
  },
  {
    key: 'details',
    header: t('team.audit.columns.details'),
    render: (e) => {
      const lines = detailLines(e.details);
      if (lines.length === 0) return t('team.audit.noDetails');
      return (
        <ul className={styles.details}>
          {lines.map((line) => (
            <li key={line.key}>
              {line.key}: {line.value}
            </li>
          ))}
        </ul>
      );
    },
  },
];

export function AuditTab() {
  const [draft, setDraft] = useState<Filters>(EMPTY);
  const [applied, setApplied] = useState<Filters>(EMPTY);
  const [offset, setOffset] = useState(0);
  const [rangeError, setRangeError] = useState(false);

  const catalogue = useQuery({
    queryKey: queryKeys.auditCatalogue,
    queryFn: ({ signal }) => auditApi.catalogue({ signal }),
    retry: false,
    staleTime: 5 * 60_000,
  });

  const params = toParams(applied, offset);
  const events = useQuery({
    queryKey: queryKeys.audit(params),
    queryFn: ({ signal }) => auditApi.list(params, { signal }),
    retry: false,
  });

  const set = (key: keyof Filters) => (value: string) => setDraft((d) => ({ ...d, [key]: value }));

  const apply = (event: FormEvent) => {
    event.preventDefault();
    if (draft.from && draft.to && draft.from > draft.to) {
      setRangeError(true);
      return;
    }
    setRangeError(false);
    setOffset(0);
    setApplied(draft);
  };

  const reset = () => {
    setDraft(EMPTY);
    setApplied(EMPTY);
    setRangeError(false);
    setOffset(0);
  };

  const options = (values: readonly string[] | undefined) =>
    (values ?? []).map((v) => ({ value: v, label: v }));

  return (
    <div className="stack">
      <form className={styles.filters} onSubmit={apply} aria-label={t('team.audit.filters')}>
        <TextField
          label={t('team.audit.actor')}
          value={draft.actor}
          autoComplete="off"
          onChange={(e) => set('actor')(e.target.value)}
        />
        <Select
          label={t('team.audit.action')}
          placeholder={t('team.audit.any')}
          options={options(catalogue.data?.actions)}
          value={draft.action}
          disabled={!catalogue.data}
          onChange={(e) => set('action')(e.target.value)}
        />
        <Select
          label={t('team.audit.targetType')}
          placeholder={t('team.audit.any')}
          options={options(catalogue.data?.target_types)}
          value={draft.targetType}
          disabled={!catalogue.data}
          onChange={(e) => set('targetType')(e.target.value)}
        />
        <TextField
          label={t('team.audit.from')}
          type="date"
          value={draft.from}
          onChange={(e) => set('from')(e.target.value)}
        />
        <TextField
          label={t('team.audit.to')}
          type="date"
          value={draft.to}
          onChange={(e) => set('to')(e.target.value)}
        />
        <div className={styles.row}>
          <Button type="submit" variant="primary">
            {t('team.audit.apply')}
          </Button>
          <Button onClick={reset}>{t('team.audit.reset')}</Button>
        </div>
      </form>
      <FormError>{rangeError ? t('team.audit.rangeInvalid') : null}</FormError>
      {catalogue.isError ? <p className={styles.muted}>{t('team.audit.catalogueFailed')}</p> : null}

      {events.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {events.isError ? (
        <div role="alert" className="stack">
          <p>{teamErrorMessage(events.error)}</p>
          <div className={styles.row}>
            <Button onClick={() => void events.refetch()}>{t('common.retry')}</Button>
          </div>
        </div>
      ) : null}
      {events.data ? (
        <>
          <DataTable
            caption={t('team.audit.caption')}
            columns={columns}
            rows={events.data.items}
            getRowKey={(e) => e.id}
            empty={t('team.audit.empty')}
          />
          <Pagination
            total={events.data.total}
            limit={events.data.limit}
            offset={events.data.offset}
            onChange={setOffset}
          />
        </>
      ) : null}
    </div>
  );
}
