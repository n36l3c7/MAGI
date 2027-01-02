import { useQuery } from '@tanstack/react-query';
import { useState, type HTMLAttributes } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, SessionLabel, SessionListParams } from '../../api/types';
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
  RouteProgress,
  Select,
  Switch,
  useContextMenu,
  type Column,
} from '../../components';
import { t } from '../../i18n';
import { IncidentBadge } from '../integrations/IncidentBadge';
import { formatDate, formatDateTime } from '../../lib/format';
import { useDebounced } from '../../lib/useDebounced';
import { personName } from '../../lib/person';
import { ContentSearch } from './ContentSearch';
import { labelItems, ManageLabelsDialog, type LabelEdit } from './labels/ManageLabelsDialog';
import { useSessionLabels } from './labels/queries';
import labelStyles from './labels/labels.module.css';
import { apiErrorText } from './errors';
import { newSessionPath, sessionPath } from './links';
import { SearchModeSwitch, type SearchMode } from './SearchModeSwitch';
import { usePendingBadges } from './tools/usePendingCalls';
import { VerdictMark } from './tools/VerdictStamp';
import { useSessionMenu } from './useSessionMenu';
import styles from './SessionListPage.module.css';

const PAGE_SIZE = 20;
/** Longest text the server searches for. */
const SEARCH_MAX = 200;
const SEARCH_PAUSE_MS = 250;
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
  const labels = useSessionLabels();
  const pending = usePendingBadges();
  const [label, setLabel] = useState<string | null>(null);
  const [onlyPinned, setOnlyPinned] = useState(false);
  const [managing, setManaging] = useState<{ initial?: LabelEdit } | null>(null);
  const labelMenu = useContextMenu<SessionLabel>();

  // A new `?q=` while the page is open (the palette again) takes over the bar.
  const [seenQuery, setSeenQuery] = useState(urlQuery);
  if (urlQuery !== seenQuery) {
    setSeenQuery(urlQuery);
    if (urlQuery !== null) {
      setMode('content');
      setSearch(urlQuery);
    }
  }

  // The server looks through every session the caller may read.
  const q = useDebounced(search.trim().slice(0, SEARCH_MAX), SEARCH_PAUSE_MS);
  const params: SessionListParams = {
    scope,
    include_archived: archived,
    limit: PAGE_SIZE,
    offset,
    ...(q ? { q } : {}),
    ...(label ? { label } : {}),
    ...(onlyPinned ? { pinned: true } : {}),
  };
  const list = useQuery({
    queryKey: queryKeys.sessionList(params),
    queryFn: ({ signal }) => sessionsApi.list(params, { signal }),
    placeholderData: (previous) => previous,
    enabled: mode === 'titles',
  });

  const filtered = scope !== 'all' || archived || q !== '' || label !== null || onlyPinned;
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
          {s.pinned ? (
            <span className={labelStyles.pin} role="img" aria-label={t('sessions.labels.pinMark')}>
              <Icon name="pin" size={16} />
            </span>
          ) : null}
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
          <IncidentBadge session={s} />
          {pending.has(s.id) ? <Badge tone="solid">{pending.get(s.id)}</Badge> : null}
          {s.verdict ? <VerdictMark verdict={s.verdict} origin={s.verdict.set_by} /> : null}
          {(s.labels ?? []).map((l) => (
            <span key={l.id} className={labelStyles.chip}>
              {l.name}
            </span>
          ))}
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
      render: (s) => (
        <>
          {s.owned ? t('sessions.list.you') : personName(s.owner_display_name, s.owner_deleted)}
          {s.owner_transferred_at ? (
            <span className={styles.transferred}>
              {t('sessions.chat.ownerTransferred', { date: formatDate(s.owner_transferred_at) })}
            </span>
          ) : null}
        </>
      ),
    },
    {
      key: 'updated',
      header: t('sessions.list.columns.updated'),
      mono: true,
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
        <RouteProgress section={t('sessions.list.title')} />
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
          setLabel(null);
          setOnlyPinned(false);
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
      <div className={labelStyles.bar} role="group" aria-label={t('sessions.labels.filterLabel')}>
        <button
          type="button"
          className={`${labelStyles.chip} ${labelStyles.filter}`}
          aria-pressed={onlyPinned}
          onClick={() => {
            setOnlyPinned((v) => !v);
            setOffset(0);
          }}
        >
          {t('sessions.labels.onlyPinned')}
        </button>
        {(labels.data ?? []).map((l) => (
          <button
            key={l.id}
            type="button"
            className={`${labelStyles.chip} ${labelStyles.filter}`}
            aria-pressed={label === l.id}
            onClick={() => {
              setLabel((current) => (current === l.id ? null : l.id));
              setOffset(0);
            }}
            {...labelMenu.bind(l)}
          >
            {l.name}
          </button>
        ))}
        <Button variant="ghost" size="sm" onClick={() => setManaging({})}>
          {t('sessions.labels.manage')}
        </Button>
      </div>
      <DataTable
        caption={t('sessions.list.caption')}
        columns={columns}
        rows={list.data.items}
        getRowKey={(s) => s.id}
        getRowProps={getRowProps}
        empty={t('sessions.list.noMatches')}
      />
      <Pagination total={total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />
      <ContextMenu
        menu={rowMenu}
        label={t('sessions.menu.label')}
        items={(session) => actions.items(session)}
      />
      <ContextMenu
        menu={labelMenu}
        label={t('sessions.labels.menuLabel')}
        items={(target) =>
          labelItems({
            rename: () => setManaging({ initial: { id: target.id, mode: 'rename' } }),
            remove: () => setManaging({ initial: { id: target.id, mode: 'delete' } }),
          })
        }
      />
      {actions.dialogs}
      <ManageLabelsDialog
        open={managing !== null}
        initial={managing?.initial}
        onClose={() => setManaging(null)}
        onDeleted={(id) => setLabel((current) => (current === id ? null : current))}
      />
    </PageLayout>
  );
}
