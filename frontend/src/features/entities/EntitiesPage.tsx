import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Navigate, Route, Routes, useNavigate, useSearchParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { entitiesApi } from '../../api/resources';
import type { EntitySearchItem } from '../../api/types';
import {
  Badge,
  Button,
  DataTable,
  FilterBar,
  PageHeader,
  PageLayout,
  Pagination,
  Select,
  Skeleton,
  TabCount,
  Tabs,
  type Column,
} from '../../components';
import { formatNumber } from '../../lib/format';
import { t } from '../../i18n';
import { entityTypeLabel } from '../resources/labels';
import { resourceErrorMessage } from '../resources/messages';
import { EntityChip } from './EntityChip';
import styles from './Entities.module.css';
import { EntityPage } from './EntityPage';
import { entityTypeSingular } from './labels';
import { entityPaths } from './paths';
import { useEntityMenu } from './useEntityMenu';

const PAGE_SIZE = 25;
const ALL = 'all';

const columns: Column<EntitySearchItem>[] = [
  {
    key: 'type',
    header: t('entities.columns.type'),
    render: (e) => <Badge mono>{entityTypeSingular(e.type)}</Badge>,
  },
  {
    key: 'value',
    header: t('entities.columns.value'),
    render: (e) => (
      <span className={styles.valueCell}>
        <EntityChip type={e.type} value={e.value} />
      </span>
    ),
  },
  {
    key: 'documents',
    header: t('entities.columns.documents'),
    align: 'right',
    mono: true,
    render: (e) => formatNumber(e.documents),
  },
];

function SearchPage() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const rowMenu = useEntityMenu();
  const q = params.get('q') ?? '';
  const type = params.get('type') ?? '';
  const offset = Math.max(0, Number(params.get('o')) || 0);
  const [text, setText] = useState(q);

  const update = (changes: Record<string, string | null>, keepOffset = false) =>
    setParams(
      (current) => {
        const next = new URLSearchParams(current);
        for (const [key, value] of Object.entries(changes)) {
          if (value === null || value === '') next.delete(key);
          else next.set(key, value);
        }
        if (!keepOffset) next.delete('o');
        return next;
      },
      { replace: true },
    );

  // The search follows the typing after a short pause.
  useEffect(() => {
    if (text.trim() === q) return;
    const timer = setTimeout(() => update({ q: text.trim() }), 250);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text]);

  const types = useQuery({
    queryKey: queryKeys.entityTypes,
    queryFn: ({ signal }) => entitiesApi.types({ signal }),
    retry: false,
  });
  const search = { q: q || undefined, type: type || undefined, limit: PAGE_SIZE, offset };
  const list = useQuery({
    queryKey: queryKeys.entitySearch(search),
    queryFn: ({ signal }) => entitiesApi.search(search, { signal }),
    retry: false,
    placeholderData: keepPreviousData,
  });

  const counts = types.data ?? [];
  const totalCount = counts.reduce((sum, c) => sum + c.count, 0);
  const tabTypes = counts.filter((c) => c.count > 0).map((c) => c.type);
  if (type && !tabTypes.includes(type)) tabTypes.push(type);

  const typeOptions = [
    { value: '', label: t('entities.search.anyType') },
    ...tabTypes.map((v) => ({ value: v, label: entityTypeLabel(v) })),
  ];

  const table = list.isError ? (
    <div role="alert" className={styles.notice}>
      <p>{resourceErrorMessage(list.error)}</p>
      <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
    </div>
  ) : list.isPending ? (
    <div role="status" aria-busy="true">
      <span className="sr-only">{t('common.loading')}</span>
      <Skeleton className={styles.skeleton} />
    </div>
  ) : (
    <>
      <DataTable
        caption={t('entities.search.tableCaption')}
        columns={columns}
        rows={list.data.items}
        getRowKey={(e) => `${e.type}:${e.value}`}
        empty={t(q || type ? 'entities.search.empty' : 'entities.search.emptyNone')}
        getRowProps={(e) => {
          const bound = rowMenu.bind({ type: e.type, value: e.value });
          return {
            ...bound,
            tabIndex: 0,
            onKeyDown: (event) => {
              bound.onKeyDown(event);
              if (event.key === 'Enter' && event.target === event.currentTarget) {
                void navigate(entityPaths.entity(e.type, e.value));
              }
            },
          };
        }}
      />
      <Pagination
        total={list.data.total}
        limit={PAGE_SIZE}
        offset={offset}
        onChange={(next) => update({ o: next > 0 ? String(next) : null }, true)}
      />
    </>
  );

  return (
    <PageLayout width="wide">
      <PageHeader
        title={t('entities.title')}
        description={
          list.data
            ? t('entities.search.total', { count: formatNumber(list.data.total) })
            : t('entities.description')
        }
      />
      <FilterBar
        searchLabel={t('entities.search.label')}
        placeholder={t('entities.search.placeholder')}
        search={text}
        onSearchChange={setText}
        onSubmit={() => update({ q: text.trim() })}
        filters={
          <Select
            label={t('entities.search.typeFilter')}
            options={typeOptions}
            value={type}
            onChange={(e) => update({ type: e.target.value })}
          />
        }
        active={
          type
            ? [
                {
                  id: 'type',
                  label: `${t('entities.search.typeFilter')}: ${entityTypeLabel(type)}`,
                  onRemove: () => update({ type: null }),
                },
              ]
            : []
        }
        onClear={() => {
          setText('');
          update({ q: null, type: null });
        }}
      />
      <div className={styles.tabsWrap}>
        <Tabs
          label={t('entities.search.typeTabs')}
          value={type || ALL}
          onChange={(id) => update({ type: id === ALL ? null : id })}
          items={[
            {
              id: ALL,
              label: (
                <>
                  {t('entities.search.all')} <TabCount>{formatNumber(totalCount)}</TabCount>
                </>
              ),
              content: table,
            },
            ...tabTypes.map((v) => ({
              id: v,
              label: (
                <>
                  {entityTypeLabel(v)}{' '}
                  <TabCount>{formatNumber(counts.find((c) => c.type === v)?.count ?? 0)}</TabCount>
                </>
              ),
              content: table,
            })),
          ]}
        />
      </div>
      {rowMenu.node}
    </PageLayout>
  );
}

/** The Entities section: search with type tabs, and the page of one entity. */
export function EntitiesPage() {
  return (
    <Routes>
      <Route index element={<SearchPage />} />
      <Route path=":type" element={<EntityPage />} />
      <Route path="*" element={<Navigate to={entityPaths.root} replace />} />
    </Routes>
  );
}
