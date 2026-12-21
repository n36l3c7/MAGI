import { useEffect, useState } from 'react';
import { usePermissions } from '../../api/auth';
import { DOC_TYPES, PERMISSIONS, TLP_LEVELS } from '../../api/types';
import {
  Button,
  DataTable,
  EmptyState,
  PageHeader,
  Pagination,
  Select,
  Skeleton,
  TextField,
  LinkButton,
} from '../../components';
import { t } from '../../i18n';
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
import { docTypeLabel, tlpLabel } from './labels';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';
import { SearchBar } from './SearchBar';
import { SearchResults } from './SearchResults';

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

export function ExplorerPage() {
  const { has } = usePermissions();
  const params = useExplorerParams();
  const { filters, sort, offset } = params;
  const collections = useCollections();
  const documents = useExplorerDocuments(filters, sort, offset);

  const canCreate = has(PERMISSIONS.documentsWriteOwn);
  const selected = collections.data?.find((c) => c.id === filters.collection);
  const archivedSelected = selected?.archived_at != null;
  const filtered = hasActiveFilters(filters);
  const data = documents.data;
  const sortChanged = sort.key !== DEFAULT_SORT.key || sort.direction !== DEFAULT_SORT.direction;

  const setFilter = (name: keyof ExplorerFilters) => (value: string) =>
    params.setFilter(name, value);

  const scope = selected && !archivedSelected ? `?c=${encodeURIComponent(selected.id)}` : '';
  const newPath = resourcePaths.newDocument + scope;
  const importPath = resourcePaths.import + scope;
  const actions = canCreate ? (
    <>
      <LinkButton to={importPath}>{t('resources.actions.import')}</LinkButton>
      <LinkButton to={newPath} variant="primary">
        {t('resources.actions.new')}
      </LinkButton>
    </>
  ) : null;

  const emptyCollection = !documents.isLoading && data?.total === 0 && !filtered && !params.search;

  return (
    <>
      <PageHeader title={t('resources.title')} actions={actions} />
      <SearchBar
        key={params.search ? `${params.search.query}|${params.search.collection}` : 'none'}
        value={params.search}
        collectionId={filters.collection}
        collections={collections.data ?? []}
        onSearch={params.setSearch}
      />
      {params.search ? (
        <SearchResults search={params.search} onClose={() => params.setSearch(null)} />
      ) : null}

      {selected ? <CollectionHeader collection={selected} /> : null}

      <form
        className={styles.filters}
        aria-label={t('resources.filters.group')}
        onSubmit={(e) => e.preventDefault()}
      >
        <Select
          label={t('resources.filters.collection')}
          placeholder={t('resources.collections.all')}
          value={filters.collection}
          options={(collections.data ?? []).map((c) => ({
            value: c.id,
            label: c.archived_at
              ? `${c.name} (${t('resources.collections.archivedLabel')})`
              : c.name,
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
        <DebouncedField
          label={t('resources.filters.tag')}
          value={filters.tag}
          onCommit={setFilter('tag')}
          mono
        />
        <DebouncedField
          label={t('resources.filters.title')}
          value={filters.title}
          onCommit={setFilter('title')}
        />
      </form>
      {filtered || sortChanged ? (
        <div>
          <Button onClick={params.clearFilters}>{t('resources.filters.reset')}</Button>
        </div>
      ) : null}

      {documents.isPending ? (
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
        <div aria-busy={documents.isFetching}>
          <DataTable
            caption={t('resources.table.caption')}
            columns={documentColumns(true)}
            rows={data?.items ?? []}
            getRowKey={(d) => d.id}
            sort={sort}
            onSortChange={params.setSort}
            empty={t('resources.table.noMatch')}
          />
          <Pagination
            total={data?.total ?? 0}
            limit={PAGE_SIZE}
            offset={offset}
            onChange={params.setOffset}
          />
        </div>
      )}
    </>
  );
}
