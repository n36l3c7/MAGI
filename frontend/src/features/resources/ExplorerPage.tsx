import { useEffect, useState, type FocusEvent, type KeyboardEvent, type MouseEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import {
  DOC_TYPES,
  PERMISSIONS,
  TLP_LEVELS,
  type DocumentSummary,
  type Folder,
} from '../../api/types';
import {
  Button,
  Checkbox,
  DataTable,
  EmptyState,
  FilterBar,
  Icon,
  LinkButton,
  Menu,
  PageHeader,
  Pagination,
  Select,
  Skeleton,
  Tabs,
  TextField,
  useShortcut,
  type ActiveFilter,
  type Column,
} from '../../components';
import { formatDateTime, formatNumber } from '../../lib/format';
import { t } from '../../i18n';
import { documentCapabilities } from './capabilities';
import { CollectionHeader } from './CollectionHeader';
import { documentColumns } from './documentColumns';
import styles from './Explorer.module.css';
import { useExplorerParams } from './explorerParams';
import { Breadcrumbs } from './folders/Breadcrumbs';
import { dragProps, dropProps } from './folders/dnd';
import { childrenOf } from './folders/folderModel';
import folderStyles from './folders/Folders.module.css';
import { FolderTree } from './folders/FolderTree';
import { RenameField } from './folders/RenameField';
import { useFolderActions, type FolderActions } from './folders/useFolderActions';
import { useFolders } from './folders/useFolders';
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
import { SelectPage, SelectRow, selectionKeys } from './selectionControls';
import { useBulkActions } from './useBulkActions';
import { useDocumentMenu } from './useDocumentMenu';
import { useSelection, type Selection } from './useSelection';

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

/** Folders come before documents in the same table. */
type Row = { folder: Folder; doc?: undefined } | { doc: DocumentSummary; folder?: undefined };

function FolderCell({ folder, actions }: { folder: Folder; actions: FolderActions }) {
  const renaming = actions.renaming?.id === folder.id && actions.renaming.place === 'table';
  return (
    <span className={folderStyles.folderCell}>
      <Icon name="resources" size={16} />
      {renaming ? (
        <RenameField
          name={folder.name}
          onSave={(name) => actions.rename(folder.id, name)}
          onDone={actions.endRename}
        />
      ) : (
        <Link
          to={resourcePaths.folder(folder.collection_id, folder.id)}
          className={folderStyles.folderName}
          draggable={false}
        >
          {folder.name}
        </Link>
      )}
      <Menu
        label={t('resources.folders.actionsFor', { name: folder.name })}
        trigger={<Icon name="more" />}
        items={actions.items({ id: folder.id }, 'table')}
      />
    </span>
  );
}

function explorerColumns(
  collectionName: (id: string) => string,
  actions: FolderActions,
  page: readonly DocumentSummary[],
  selection: Selection,
): Column<Row>[] {
  const select: Column<Row> = {
    key: 'select',
    header: <SelectPage page={page} selection={selection} />,
    headerText: t('resources.bulk.selectPage'),
    // Folders are not selectable.
    render: (row) =>
      row.doc ? <SelectRow doc={row.doc} page={page} selection={selection} /> : null,
  };
  const columns: Column<Row>[] = documentColumns(true, collectionName).map((column) => ({
    ...column,
    render: (row: Row) => {
      if (row.doc) return column.render(row.doc);
      switch (column.key) {
        case 'title':
          return <FolderCell folder={row.folder} actions={actions} />;
        case 'doc_type':
          return t('resources.folders.kind');
        case 'updated_at':
          return formatDateTime(row.folder.updated_at);
        default:
          return '—';
      }
    },
  }));
  return [select, ...columns];
}

export function ExplorerPage() {
  const { has } = usePermissions();
  const navigate = useNavigate();
  const params = useExplorerParams();
  const { filters, sort, offset } = params;
  const collections = useCollections();
  const selectedId = filters.collection || null;
  const openFolder = params.folder || null;
  // Inside a collection the list is one folder. Filtering at its top searches all of it.
  const folderParam = selectedId
    ? (openFolder ?? (hasActiveFilters(filters) ? undefined : 'root'))
    : undefined;
  const documents = useExplorerDocuments(filters, sort, offset, false, folderParam);
  const folders = useFolders(selectedId);
  // Sorting keeps the selection; another folder, filter or search drops it.
  const selectionKey = JSON.stringify([filters, params.folder, params.search]);
  const selection = useSelection(selectionKey);
  const bulk = useBulkActions(selection, selectionKey);
  const docMenu = useDocumentMenu({
    bulk: (doc) => (selection.has(doc.id) ? bulk.items : null),
    onTrashed: (doc) => selection.remove(doc.id),
  });
  const page = documents.data?.items ?? [];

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
  const folderList = folders.data?.items ?? [];
  const actions = useFolderActions(selected, folderList, openFolder);
  const current = folderList.find((f) => f.id === openFolder);
  const missingFolder = openFolder !== null && folders.data !== undefined && !current;
  const childFolders =
    selected && !filtered && offset === 0 ? childrenOf(folderList, openFolder) : [];
  const rows: Row[] = [
    ...childFolders.map((folder) => ({ folder })),
    ...(data?.items ?? []).map((doc) => ({ doc })),
  ];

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
      if (focused && selection.has(focused.id)) {
        if (bulk.items.some((i) => i.id === 'delete')) bulk.requestDelete();
      } else if (focused && documentCapabilities(has, focused).delete) {
        docMenu.requestTrash(focused);
      }
    },
    { description: t('resources.shortcuts.trash'), enabled: focused !== null },
  );

  const links = selected && !archivedSelected ? actions.documentLinks(openFolder) : null;
  const newPath = links?.create ?? resourcePaths.newDocument;
  const importPath = links?.import ?? resourcePaths.import;
  const headerActions = canCreate ? (
    <>
      <LinkButton to={importPath}>{t('resources.actions.import')}</LinkButton>
      <LinkButton to={newPath} variant="primary">
        {t('resources.actions.new')}
      </LinkButton>
    </>
  ) : null;

  const emptyCollection =
    !documents.isLoading &&
    data?.total === 0 &&
    !filtered &&
    !params.search &&
    childFolders.length === 0;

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

  const documentRow = (doc: DocumentSummary) => {
    const bound = docMenu.menu.bind(doc);
    return {
      ...bound,
      ...(selected && documentCapabilities(has, doc).edit
        ? dragProps({
            kind: 'document',
            id: doc.id,
            name: doc.title,
            parentId: doc.folder_id ?? null,
          })
        : {}),
      tabIndex: 0,
      'aria-selected':
        selection.has(doc.id) || docMenu.menu.state?.target.id === doc.id || undefined,
      // Shift-click selects a range, not the text under it.
      onMouseDown: (event: MouseEvent<HTMLTableRowElement>) => {
        if (event.shiftKey) event.preventDefault();
      },
      onFocus: () => setFocused(doc),
      onBlur: (event: FocusEvent<HTMLTableRowElement>) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setFocused((current) => (current?.id === doc.id ? null : current));
        }
      },
      onClick: (event: MouseEvent<HTMLTableRowElement>) => {
        if ((event.target as Element).closest('a, button, label, input')) return;
        if (event.shiftKey || event.ctrlKey || event.metaKey) {
          selection.toggle(doc, page, event.shiftKey);
        } else {
          docMenu.open(doc);
        }
      },
      onKeyDown: (event: KeyboardEvent<HTMLTableRowElement>) => {
        bound.onKeyDown(event);
        if (event.target !== event.currentTarget) return;
        if (event.key === 'Enter') docMenu.open(doc);
        if (event.key === ' ') {
          event.preventDefault();
          selection.toggle(doc, page);
        }
      },
    };
  };

  const folderRow = (folder: Folder) => {
    const bound = actions.bind({ id: folder.id }, 'table');
    return {
      ...bound,
      ...(actions.canManage
        ? dragProps({
            kind: 'folder',
            id: folder.id,
            name: folder.name,
            parentId: folder.parent_id,
          })
        : {}),
      ...dropProps(folder.id, actions.drop),
      tabIndex: 0,
      'data-folder': `table:${folder.id}`,
      onDoubleClick: (event: MouseEvent<HTMLTableRowElement>) => {
        if ((event.target as Element).closest('a, button')) return;
        actions.open(folder.id);
      },
      onKeyDown: (event: KeyboardEvent<HTMLTableRowElement>) => {
        bound.onKeyDown(event);
        if (event.defaultPrevented || event.target !== event.currentTarget) return;
        if (event.key === 'Enter') actions.open(folder.id);
        else actions.keys(event, folder, 'table');
      },
    };
  };

  const list = documents.isPending ? (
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
      title={t(
        current
          ? 'resources.folders.emptyTitle'
          : selected
            ? 'resources.empty.collectionTitle'
            : 'resources.empty.title',
      )}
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
        columns={explorerColumns(collectionName, actions, page, selection)}
        rows={rows}
        getRowKey={(row) => (row.doc ? row.doc.id : `folder-${row.folder.id}`)}
        sort={sort}
        onSortChange={params.setSort}
        empty={<span className={styles.noMatch}>{t('resources.table.noMatch')}</span>}
        getRowProps={(row) => (row.doc ? documentRow(row.doc) : folderRow(row.folder))}
      />
      <Pagination
        total={data?.total ?? 0}
        limit={PAGE_SIZE}
        offset={offset}
        onChange={(next) => {
          // What is on another page is not acted on unseen.
          selection.clear();
          params.setOffset(next);
        }}
      />
    </div>
  );

  const selectable = (
    // The keys come from the focusable rows and checkboxes inside.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div className={styles.selectable} onKeyDown={selectionKeys(page, selection)}>
      {bulk.bar}
      {list}
    </div>
  );
  const body = selected ? (
    // Right click on empty space: create here. The toolbar above has the same actions.
    <div
      onContextMenu={actions.bind({ id: openFolder, space: true }).onContextMenu}
      className={folderStyles.content}
    >
      {selectable}
    </div>
  ) : (
    selectable
  );

  const tabValue = (DOC_TYPES as readonly string[]).includes(filters.docType)
    ? filters.docType
    : ALL_TYPES;
  const tabItems = [ALL_TYPES, ...DOC_TYPES].map((id) => ({
    id,
    label: id === ALL_TYPES ? t('resources.filters.allTypes') : docTypeLabel(id),
    content: body,
  }));

  const tabs = (
    <Tabs
      label={t('resources.filters.typeTabs')}
      value={tabValue}
      onChange={(id) => params.setFilter('docType', id === ALL_TYPES ? '' : id)}
      items={tabItems}
    />
  );

  return (
    <>
      <PageHeader
        title={t('resources.title')}
        description={
          data ? t('resources.description', { count: formatNumber(data.total) }) : undefined
        }
        actions={headerActions}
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

      {selected ? (
        <div className={folderStyles.layout}>
          <div>
            {folders.isError ? (
              <div role="alert" className={styles.inlineError}>
                <p>{resourceErrorMessage(folders.error)}</p>
                <Button onClick={() => void folders.refetch()}>{t('common.retry')}</Button>
              </div>
            ) : (
              <FolderTree
                collection={selected}
                folders={folderList}
                openId={openFolder}
                actions={actions}
              />
            )}
          </div>
          <div className={folderStyles.content}>
            <Breadcrumbs
              collection={selected}
              folders={folderList}
              openId={openFolder}
              actions={actions}
            />
            {actions.canManage ? (
              <div className={folderStyles.toolbar}>
                <Button onClick={() => actions.startCreate(openFolder)}>
                  <Icon name="plus" size={16} />
                  {t('resources.folders.new')}
                </Button>
                {current ? (
                  <Menu
                    label={t('resources.folders.actionsFor', { name: current.name })}
                    trigger={<Icon name="more" />}
                    items={actions.items({ id: current.id }, 'tree')}
                  />
                ) : null}
              </div>
            ) : null}
            {missingFolder ? (
              <div role="alert" className={styles.inlineError}>
                <p>{t('resources.folders.missing')}</p>
                <Link to={resourcePaths.folder(selected.id, null)}>
                  {t('resources.folders.backToTop')}
                </Link>
              </div>
            ) : null}
            {tabs}
          </div>
        </div>
      ) : (
        tabs
      )}
      {docMenu.node}
      {bulk.node}
      {actions.node}
    </>
  );
}
