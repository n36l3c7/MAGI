import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { DOC_TYPES, PERMISSIONS, TLP_LEVELS, type DocumentSummary } from '../../api/types';
import {
  Button,
  Checkbox,
  DataTable,
  EmptyState,
  FilterBar,
  LinkButton,
  PageHeader,
  Pagination,
  Select,
  Skeleton,
  Tabs,
  TextField,
  useShortcut,
  type ActiveFilter,
} from '../../components';
import { formatNumber } from '../../lib/format';
import { t } from '../../i18n';
import { documentCapabilities } from './capabilities';
import { CollectionHeader } from './CollectionHeader';
import { documentColumns } from './documentColumns';
import styles from './Explorer.module.css';
import { useExplorerParams } from './explorerParams';
import {
  DEFAULT_SORT,
  PAGE_SIZE,
  hasActiveFilters,
  useExplorerDocuments,
  type ExplorerFilters,
} from './explorerQuery';
import { useCollections } from './hooks';
import { docTypeLabel, tlpLabel, visibilityLabel } from './labels';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';
import { SearchResults } from './SearchResults';
import { useDocumentMenu } from './useDocumentMenu';

/** Text filters wait for a pause in typing before they change the URL. */
function DebouncedField({
  label,
  value,
  onCommit,
  mono,
}: {
  label: string;
  value: string;
  onCommit: (value: string) => void;
  mono?: boolean;
}) {
  const [draft, setDraft] = useState(value);
  // The URL changed from outside (reset button, Back): show its value instead of the draft.
  const [seen, setSeen] = useState(value);
  if (seen !== value) {
    setSeen(value);
    setDraft(value);
  }
  useEffect(() => {
    if (draft === value) return;
    const timer = window.setTimeout(() => onCommit(draft), 300);
    return () => window.clearTimeout(timer);
  }, [draft, value, onCommit]);
  return (
    <TextField
      label={label}
      value={draft}
      mono={mono}
      autoComplete="off"
      onChange={(e) => setDraft(e.target.value)}
    />
  );
}

const ALL_TYPES = 'all';

export function ExplorerPage() {
  const { has } = usePermissions();
  const navigate = useNavigate();
  const params = useExplorerParams();
  const { filters, sort, offset } = params;
  const collections = useCollections();
  const documents = useExplorerDocuments(filters, sort, offset);
  const docMenu = useDocumentMenu();

  // Search draft: the query is committed with Enter, the scope and grouping with it.
  const [query, setQuery] = useState(params.search?.query ?? '');
  const [scope, setScope] = useState(params.search?.collection ?? filters.collection);
  const [group, setGroup] = useState(params.search?.group ?? false);
  const [missing, setMissing] = useState(false);
  // The search was closed or changed from outside (Back): the draft follows the URL.
  const searchKey = params.search ? `${params.search.query}|${params.search.collection}` : 'none';
  const [seenKey, setSeenKey] = useState(searchKey);
  if (seenKey !== searchKey) {
    setSeenKey(searchKey);
    setQuery(params.search?.query ?? '');
    setScope(params.search?.collection ?? filters.collection);
  }

  const [focused, setFocused] = useState<DocumentSummary | null>(null);

  const canCreate = has(PERMISSIONS.documentsWriteOwn);
  const selected = collections.data?.find((c) => c.id === filters.collection);
  const archivedSelected = selected?.archived_at != null;
  const filtered = hasActiveFilters(filters);
  const data = documents.data;
  const sortChanged = sort.key !== DEFAULT_SORT.key || sort.direction !== DEFAULT_SORT.direction;
  const collectionName = (id: string) => collections.data?.find((c) => c.id === id)?.name ?? '';

  useShortcut(
    'e',
    () => {
      if (focused && documentCapabilities(has, focused).edit) {
        void navigate(resourcePaths.document(focused.id, 'edit'));
      }
    },
    { description: t('resources.shortcuts.edit'), enabled: focused !== null },
  );
  useShortcut(
    'Delete',
    () => {
      if (focused && documentCapabilities(has, focused).delete) docMenu.requestTrash(focused);
    },
    { description: t('resources.shortcuts.trash'), enabled: focused !== null },
  );

  const scopeParam = selected && !archivedSelected ? `?c=${encodeURIComponent(selected.id)}` : '';
  const newPath = resourcePaths.newDocument + scopeParam;
  const importPath = resourcePaths.import + scopeParam;
  const actions = canCreate ? (
    <>
      <LinkButton to={importPath}>{t('resources.actions.import')}</LinkButton>
      <LinkButton to={newPath} variant="primary">
        {t('resources.actions.new')}
      </LinkButton>
    </>
  ) : null;

  const emptyCollection = !documents.isLoading && data?.total === 0 && !filtered && !params.search;

  const submit = () => {
    if (!query.trim()) {
      setMissing(true);
      return;
    }
    setMissing(false);
    params.setSearch({ query, collection: scope, group });
  };

  const active: ActiveFilter[] = [];
  const chip = (id: keyof ExplorerFilters, name: string, shown: string) =>
    active.push({
      id,
      label: `${name}: ${shown}`,
      onRemove: () => params.setFilter(id, ''),
    });
  if (filters.collection) {
    chip('collection', t('resources.filters.collection'), selected?.name ?? filters.collection);
  }
  if (filters.docType) chip('docType', t('resources.filters.type'), docTypeLabel(filters.docType));
  if (filters.tlp) chip('tlp', t('resources.filters.tlp'), tlpLabel(filters.tlp).split(' ')[0]!);
  if (filters.visibility) {
    chip('visibility', t('resources.filters.visibility'), visibilityLabel(filters.visibility));
  }
  if (filters.tag) chip('tag', t('resources.filters.tag'), filters.tag);
  if (filters.title) chip('title', t('resources.filters.title'), filters.title);
  const reviewOptions = [
    { value: 'due', label: t('teamwork.review.filterDue') },
    { value: 'overdue', label: t('teamwork.review.filterOverdue') },
    { value: 'none', label: t('teamwork.review.filterNone') },
  ];
  if (filters.review) {
    chip(
      'review',
      t('teamwork.review.filter'),
      reviewOptions.find((o) => o.value === filters.review)?.label ?? filters.review,
    );
  }

  const filterFields = (
    <>
      <Select
        label={t('resources.search.collection')}
        placeholder={t('resources.search.allCollections')}
        value={scope}
        options={(collections.data ?? []).map((c) => ({ value: c.id, label: c.name }))}
        onChange={(e) => setScope(e.target.value)}
      />
      <Checkbox
        label={t('resources.search.group')}
        hint={t('resources.search.groupHint')}
        checked={group}
        onChange={(e) => {
          setGroup(e.target.checked);
          if (params.search) params.setSearch({ ...params.search, group: e.target.checked });
        }}
      />
      <hr className={styles.sep} />
      <Select
        label={t('resources.filters.collection')}
        placeholder={t('resources.collections.all')}
        value={filters.collection}
        options={(collections.data ?? []).map((c) => ({
          value: c.id,
          label: c.archived_at ? `${c.name} (${t('resources.collections.archivedLabel')})` : c.name,
        }))}
        onChange={(e) => params.setFilter('collection', e.target.value)}
      />
      <Select
        label={t('resources.filters.type')}
        placeholder={t('resources.filters.any')}
        value={filters.docType}
        options={DOC_TYPES.map((v) => ({ value: v, label: docTypeLabel(v) }))}
        onChange={(e) => params.setFilter('docType', e.target.value)}
      />
      <Select
        label={t('resources.filters.tlp')}
        placeholder={t('resources.filters.any')}
        value={filters.tlp}
        options={TLP_LEVELS.map((v) => ({ value: v, label: tlpLabel(v) }))}
        onChange={(e) => params.setFilter('tlp', e.target.value)}
      />
      <Select
        label={t('resources.filters.visibility')}
        placeholder={t('resources.filters.any')}
        value={filters.visibility}
        options={[
          { value: 'personal', label: t('resources.visibility.personal') },
          { value: 'shared', label: t('resources.visibility.shared') },
        ]}
        onChange={(e) => params.setFilter('visibility', e.target.value)}
      />
      <Select
        label={t('teamwork.review.filter')}
        placeholder={t('resources.filters.any')}
        value={filters.review ?? ''}
        options={reviewOptions}
        onChange={(e) => params.setFilter('review', e.target.value)}
      />
      <DebouncedField
        label={t('resources.filters.tag')}
        value={filters.tag}
        onCommit={(v) => params.setFilter('tag', v)}
        mono
      />
      <DebouncedField
        label={t('resources.filters.title')}
        value={filters.title}
        onCommit={(v) => params.setFilter('title', v)}
      />
    </>
  );

  const body = documents.isPending ? (
    <div role="status" aria-busy="true" className={styles.tableSkeleton}>
      <span className="sr-only">{t('common.loading')}</span>
      <Skeleton className={styles.rowSkeleton} />
      <Skeleton className={styles.rowSkeleton} />
      <Skeleton className={styles.rowSkeleton} />
    </div>
  ) : documents.isError ? (
    <div role="alert" className={styles.inlineError}>
      <p>{resourceErrorMessage(documents.error)}</p>
      <Button onClick={() => void documents.refetch()}>{t('common.retry')}</Button>
    </div>
  ) : emptyCollection ? (
    <EmptyState
      title={t(selected ? 'resources.empty.collectionTitle' : 'resources.empty.title')}
      code={t('resources.description', { count: formatNumber(0) })}
      action={
        canCreate && !archivedSelected ? (
          <div className={styles.actions}>
            <LinkButton to={newPath} variant="primary">
              {t('resources.actions.new')}
            </LinkButton>
            <LinkButton to={importPath}>{t('resources.actions.import')}</LinkButton>
          </div>
        ) : null
      }
    >
      {t(canCreate ? 'resources.empty.body' : 'resources.empty.bodyReader')}
    </EmptyState>
  ) : (
    <div aria-busy={documents.isFetching} className={styles.tableWrap}>
      <DataTable
        caption={t('resources.table.caption')}
        columns={documentColumns(true, collectionName)}
        rows={data?.items ?? []}
        getRowKey={(d) => d.id}
        sort={sort}
        onSortChange={params.setSort}
        empty={<span className={styles.noMatch}>{t('resources.table.noMatch')}</span>}
        getRowProps={(doc) => {
          const bound = docMenu.menu.bind(doc);
          return {
            ...bound,
            tabIndex: 0,
            'aria-selected': docMenu.menu.state?.target.id === doc.id || undefined,
            onFocus: () => setFocused(doc),
            onBlur: (event) => {
              if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                setFocused((current) => (current?.id === doc.id ? null : current));
              }
            },
            onClick: (event) => {
              if ((event.target as Element).closest('a, button')) return;
              docMenu.open(doc);
            },
            onKeyDown: (event) => {
              bound.onKeyDown(event);
              if (event.key === 'Enter' && event.target === event.currentTarget) docMenu.open(doc);
            },
          };
        }}
      />
      <Pagination
        total={data?.total ?? 0}
        limit={PAGE_SIZE}
        offset={offset}
        onChange={params.setOffset}
      />
    </div>
  );

  const tabValue = (DOC_TYPES as readonly string[]).includes(filters.docType)
    ? filters.docType
    : ALL_TYPES;
  const tabItems = [ALL_TYPES, ...DOC_TYPES].map((id) => ({
    id,
    label: id === ALL_TYPES ? t('resources.filters.allTypes') : docTypeLabel(id),
    content: body,
  }));

  return (
    <>
      <PageHeader
        title={t('resources.title')}
        description={
          data ? t('resources.description', { count: formatNumber(data.total) }) : undefined
        }
        actions={actions}
      />
      <FilterBar
        searchLabel={t('resources.search.label')}
        placeholder={t('resources.search.placeholder')}
        search={query}
        onSearchChange={(value) => {
          setQuery(value);
          if (value.trim()) setMissing(false);
        }}
        onSubmit={submit}
        filters={<div className={styles.filterFields}>{filterFields}</div>}
        active={active}
      />
      {missing ? (
        <p role="alert" className={styles.problem}>
          {t('resources.search.required')}
        </p>
      ) : null}
      {filtered || sortChanged ? (
        <div>
          <Button size="sm" variant="ghost" onClick={params.clearFilters}>
            {t('resources.filters.reset')}
          </Button>
        </div>
      ) : null}
      {params.search ? (
        <SearchResults search={params.search} onClose={() => params.setSearch(null)} />
      ) : null}

      {selected ? <CollectionHeader collection={selected} /> : null}

      <Tabs
        label={t('resources.filters.typeTabs')}
        value={tabValue}
        onChange={(id) => params.setFilter('docType', id === ALL_TYPES ? '' : id)}
        items={tabItems}
      />
      {docMenu.node}
    </>
  );
}
