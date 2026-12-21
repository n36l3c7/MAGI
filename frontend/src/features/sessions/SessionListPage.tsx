import { useQuery } from '@tanstack/react-query';
import { useState, type HTMLAttributes } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, SessionListParams } from '../../api/types';
import {
  Badge,
  Button,
  ContextMenu,
  DataTable,
  EmptyState,
  FilterBar,
  Icon,
  LinkButton,
  Menu,
  PageHeader,
  PageLayout,
  Pagination,
  Select,
  Skeleton,
  Switch,
  useContextMenu,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { ContentSearch } from './ContentSearch';
import { apiErrorText } from './errors';
import { newSessionPath, sessionPath } from './links';
import { SearchModeSwitch, type SearchMode } from './SearchModeSwitch';
import { useSessionMenu } from './useSessionMenu';
import styles from './SessionListPage.module.css';

const PAGE_SIZE = 20;
/** With a title filter the page is not enough: look through this many sessions. */
const SEARCH_WINDOW = 200;
type Scope = NonNullable<SessionListParams['scope']>;

const SCOPE_LABEL: Record<Scope, string> = {
  all: 'sessions.list.scopeAll',
  mine: 'sessions.list.scopeMine',
  shared: 'sessions.list.scopeShared',
};

/** "All sessions": the list behind the sidebar's recent ones. */
export function SessionListPage() {
  const navigate = useNavigate();
  const [scope, setScope] = useState<Scope>('all');
  const [archived, setArchived] = useState(false);
  // `?q=` (from the palette) opens the content search with that text.
  const [urlParams] = useSearchParams();
  const urlQuery = urlParams.get('q');
  const [mode, setMode] = useState<SearchMode>(urlQuery !== null ? 'content' : 'titles');
  const [search, setSearch] = useState(urlQuery ?? '');
  const [offset, setOffset] = useState(0);
  const rowMenu = useContextMenu<ChatSession>();
  const actions = useSessionMenu();

  // A new `?q=` while the page is open (the palette again) takes over the bar.
  const [seenQuery, setSeenQuery] = useState(urlQuery);
  if (urlQuery !== seenQuery) {
    setSeenQuery(urlQuery);
    if (urlQuery !== null) {
      setMode('content');
      setSearch(urlQuery);
    }
  }

  const needle = search.trim().toLowerCase();
  const params: SessionListParams = {
    scope,
    include_archived: archived,
    limit: needle ? SEARCH_WINDOW : PAGE_SIZE,
    offset: needle ? 0 : offset,
  };
  const list = useQuery({
    queryKey: queryKeys.sessionList(params),
    queryFn: ({ signal }) => sessionsApi.list(params, { signal }),
    placeholderData: (previous) => previous,
    enabled: mode === 'titles',
  });

  const filtered = scope !== 'all' || archived || needle !== '';
  const active = [
    ...(scope !== 'all'
      ? [
          {
            id: 'scope',
            label: `${t('sessions.list.scope')}: ${t(SCOPE_LABEL[scope] as 'sessions.list.scopeAll')}`,
            onRemove: () => setScope('all'),
          },
        ]
      : []),
    ...(archived
      ? [
          {
            id: 'archived',
            label: t('sessions.list.archivedIncluded'),
            onRemove: () => setArchived(false),
          },
        ]
      : []),
  ];

  const columns: Column<ChatSession>[] = [
    {
      key: 'title',
      header: t('sessions.list.columns.title'),
      render: (s) => (
        <span className={styles.titleCell}>
          <Link to={sessionPath(s.id)} className={styles.titleLink}>
            {s.title}
          </Link>
          {s.visibility === 'shared' ? <Badge>{t('sessions.list.shared')}</Badge> : null}
          {!s.owned ? (
            <Badge tone="muted">
              {t('sessions.list.levelBadge', { level: t(`sessions.chat.levels.${s.my_level}`) })}
            </Badge>
          ) : null}
          {s.archived_at ? <Badge tone="muted">{t('sessions.list.archived')}</Badge> : null}
        </span>
      ),
    },
    {
      key: 'model',
      header: t('sessions.list.columns.model'),
      mono: true,
      render: (s) => `${s.provider} · ${s.model}`,
    },
    {
      key: 'owner',
      header: t('sessions.list.columns.owner'),
      render: (s) => (s.owned ? t('sessions.list.you') : s.owner_display_name),
    },
    {
      key: 'updated',
      header: t('sessions.list.columns.updated'),
      render: (s) => formatDateTime(s.updated_at),
    },
    {
      key: 'actions',
      header: <span className="sr-only">{t('sessions.list.columns.actions')}</span>,
      align: 'right',
      render: (s) => (
        <Menu
          label={t('sessions.list.actionsFor', { title: s.title })}
          trigger={<Icon name="more" size={20} />}
          alignEnd
          items={actions.items(s)}
        />
      ),
    },
  ];

  const getRowProps = (s: ChatSession): HTMLAttributes<HTMLTableRowElement> => {
    const bound = rowMenu.bind(s);
    return {
      ...bound,
      tabIndex: 0,
      onKeyDown: (event) => {
        bound.onKeyDown(event);
        if (event.defaultPrevented) return;
        if (event.key === 'Enter' && event.target === event.currentTarget) {
          void navigate(sessionPath(s.id));
        }
      },
    };
  };

  const header = (
    <PageHeader
      title={t('sessions.list.title')}
      description={t('sessions.list.description')}
      actions={
        <LinkButton to={newSessionPath} variant="primary">
          {t('sessions.list.new')}
        </LinkButton>
      }
    />
  );

  const modeSwitch = <SearchModeSwitch mode={mode} onChange={setMode} />;
  if (mode === 'content') {
    return (
      <PageLayout>
        {header}
        <ContentSearch search={search} onSearchChange={setSearch} modeSwitch={modeSwitch} />
      </PageLayout>
    );
  }

  if (list.isPending) {
    return (
      <PageLayout>
        {header}
        <div aria-busy="true" className={styles.skeleton}>
          <Skeleton className={styles.skeletonRow} />
          <Skeleton className={styles.skeletonRow} />
          <Skeleton className={styles.skeletonRow} />
        </div>
      </PageLayout>
    );
  }
  if (list.isError) {
    return (
      <PageLayout>
        {header}
        <div role="alert" className={styles.error}>
          <p>{apiErrorText(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      </PageLayout>
    );
  }

  const { total } = list.data;
  if (total === 0 && !filtered) {
    return (
      <PageLayout>
        {header}
        <EmptyState
          title={t('sessions.list.emptyTitle')}
          action={
            <LinkButton to={newSessionPath} variant="primary">
              {t('sessions.list.emptyAction')}
            </LinkButton>
          }
        >
          {t('sessions.list.emptyBody')}
        </EmptyState>
      </PageLayout>
    );
  }

  const items = needle
    ? list.data.items.filter((s) => s.title.toLowerCase().includes(needle))
    : list.data.items;

  return (
    <PageLayout>
      {header}
      {modeSwitch}
      <FilterBar
        searchLabel={t('sessions.list.search')}
        placeholder={t('sessions.list.searchPlaceholder')}
        search={search}
        onSearchChange={(value) => {
          setSearch(value);
          setOffset(0);
        }}
        active={active}
        onClear={() => {
          setScope('all');
          setArchived(false);
        }}
        filters={
          <div className={styles.filters}>
            <Select
              label={t('sessions.list.scope')}
              value={scope}
              onChange={(event) => {
                setScope(event.target.value as Scope);
                setOffset(0);
              }}
              options={[
                { value: 'all', label: t('sessions.list.scopeAll') },
                { value: 'mine', label: t('sessions.list.scopeMine') },
                { value: 'shared', label: t('sessions.list.scopeShared') },
              ]}
            />
            <Switch
              label={t('sessions.list.showArchived')}
              checked={archived}
              onChange={(event) => {
                setArchived(event.target.checked);
                setOffset(0);
              }}
            />
          </div>
        }
      />
      <DataTable
        caption={t('sessions.list.caption')}
        columns={columns}
        rows={items}
        getRowKey={(s) => s.id}
        getRowProps={getRowProps}
        empty={t('sessions.list.noMatches')}
      />
      {needle ? null : (
        <Pagination total={total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />
      )}
      <ContextMenu
        menu={rowMenu}
        label={t('sessions.menu.label')}
        items={(session) => actions.items(session)}
      />
      {actions.dialogs}
    </PageLayout>
  );
}
