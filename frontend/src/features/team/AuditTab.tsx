import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { auditApi } from '../../api/resources';
import type { AuditEvent, AuditListParams } from '../../api/types';
import {
  Badge,
  Button,
  ContextMenu,
  DataTable,
  FilterBar,
  FormError,
  Pagination,
  Select,
  Skeleton,
  TextField,
  useContextMenu,
  useToast,
  type ActiveFilter,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { actionLabel, targetTypeLabel } from './actionLabels';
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
    mono: true,
    render: (e) => formatDateTime(e.at),
  },
  {
    key: 'actor',
    header: t('team.audit.columns.actor'),
    mono: true,
    render: (e) => {
      const actor = e.actor_username ?? t('team.audit.system');
      if (!e.api_key_public_id) return actor;
      return (
        <span className={styles.stacked}>
          <span>{actor}</span>
          <span>
            <Badge mono>{t('team.audit.keyTag', { id: e.api_key_public_id })}</Badge>
          </span>
        </span>
      );
    },
  },
  {
    key: 'action',
    header: t('team.audit.columns.action'),
    render: (e) => {
      const label = actionLabel(e.action);
      return (
        <span className={styles.stacked}>
          <span className={styles.actionName}>{label}</span>
          {label === e.action ? null : <span className={styles.code}>{e.action}</span>}
        </span>
      );
    },
  },
  {
    key: 'target',
    header: t('team.audit.columns.target'),
    mono: true,
    render: (e) => {
      const type = targetTypeLabel(e.target_type);
      return e.target_id ? `${type} ${e.target_id}` : type;
    },
  },
  {
    key: 'details',
    header: t('team.audit.columns.details'),
    render: (e) => {
      const lines = detailLines(e.details, e.action);
      const key = e.api_key_public_id;
      if (lines.length === 0 && !key) return t('team.audit.noDetails');
      return (
        <ul className={styles.details}>
          {key ? <li>{t('team.audit.keyDetail', { id: key })}</li> : null}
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
  const toast = useToast();
  const [applied, setApplied] = useState<Filters>(EMPTY);
  const [actorDraft, setActorDraft] = useState('');
  const [offset, setOffset] = useState(0);
  const [rangeError, setRangeError] = useState(false);
  const menu = useContextMenu<AuditEvent>();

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

  /** Changes the applied filters, refusing an inverted date range before asking the server. */
  const update = (patch: Partial<Filters>) => {
    const next = { ...applied, ...patch };
    if (next.from && next.to && next.from > next.to) {
      setRangeError(true);
      return;
    }
    setRangeError(false);
    setOffset(0);
    setApplied(next);
  };

  const reset = () => {
    setApplied(EMPTY);
    setActorDraft('');
    setRangeError(false);
    setOffset(0);
  };

  const options = (values: readonly string[] | undefined) =>
    (values ?? []).map((v) => ({ value: v, label: v }));

  const active: ActiveFilter[] = [];
  if (applied.actor) {
    active.push({
      id: 'actor',
      label: `${t('team.audit.actor')}: ${applied.actor}`,
      onRemove: () => {
        setActorDraft('');
        update({ actor: '' });
      },
    });
  }
  if (applied.action) {
    active.push({
      id: 'action',
      label: `${t('team.audit.action')}: ${applied.action}`,
      onRemove: () => update({ action: '' }),
    });
  }
  if (applied.targetType) {
    active.push({
      id: 'targetType',
      label: `${t('team.audit.targetType')}: ${targetTypeLabel(applied.targetType)}`,
      onRemove: () => update({ targetType: '' }),
    });
  }
  if (applied.from) {
    active.push({
      id: 'from',
      label: `${t('team.audit.from')}: ${applied.from}`,
      onRemove: () => update({ from: '' }),
    });
  }
  if (applied.to) {
    active.push({
      id: 'to',
      label: `${t('team.audit.to')}: ${applied.to}`,
      onRemove: () => update({ to: '' }),
    });
  }

  const copyId = async (event: AuditEvent) => {
    try {
      await navigator.clipboard.writeText(event.id);
      toast.show(t('team.audit.copied'));
    } catch {
      toast.show(t('team.audit.copyFailed'));
    }
  };

  return (
    <div className="stack">
      <FilterBar
        searchLabel={t('team.audit.actor')}
        placeholder={t('team.audit.actorPlaceholder')}
        search={actorDraft}
        onSearchChange={setActorDraft}
        onSubmit={() => update({ actor: actorDraft.trim() })}
        active={active}
        onClear={reset}
        filters={
          <div className={styles.filterFields}>
            <Select
              label={t('team.audit.action')}
              placeholder={t('team.audit.any')}
              options={options(catalogue.data?.actions)}
              value={applied.action}
              disabled={!catalogue.data}
              onChange={(e) => update({ action: e.target.value })}
            />
            <Select
              label={t('team.audit.targetType')}
              placeholder={t('team.audit.any')}
              options={options(catalogue.data?.target_types).map((o) => ({
                ...o,
                label: targetTypeLabel(o.value),
              }))}
              value={applied.targetType}
              disabled={!catalogue.data}
              onChange={(e) => update({ targetType: e.target.value })}
            />
            <TextField
              label={t('team.audit.from')}
              type="date"
              value={applied.from}
              onChange={(e) => update({ from: e.target.value })}
            />
            <TextField
              label={t('team.audit.to')}
              type="date"
              value={applied.to}
              onChange={(e) => update({ to: e.target.value })}
            />
          </div>
        }
      />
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
          <div className={styles.stream}>
            <DataTable
              caption={t('team.audit.caption')}
              columns={columns}
              rows={events.data.items}
              getRowKey={(e) => e.id}
              empty={t('team.audit.empty')}
              getRowProps={(e) => ({
                ...menu.bind(e),
                tabIndex: 0,
                'aria-selected': menu.state?.target.id === e.id || undefined,
              })}
            />
          </div>
          <Pagination
            total={events.data.total}
            limit={events.data.limit}
            offset={events.data.offset}
            onChange={setOffset}
          />
        </>
      ) : null}
      <ContextMenu
        menu={menu}
        label={t('team.audit.menuLabel')}
        items={(e) => [
          { id: 'copy', label: t('team.audit.copyId'), onSelect: () => void copyId(e) },
          ...(e.actor_username
            ? [
                {
                  id: 'actor',
                  label: t('team.audit.filterActor'),
                  separated: true,
                  onSelect: () => {
                    setActorDraft(e.actor_username ?? '');
                    update({ actor: e.actor_username ?? '' });
                  },
                },
              ]
            : []),
          {
            id: 'target',
            label: t('team.audit.filterTarget'),
            separated: !e.actor_username,
            onSelect: () => update({ targetType: e.target_type }),
          },
        ]}
      />
    </div>
  );
}
