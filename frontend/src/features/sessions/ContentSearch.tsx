import { useInfiniteQuery } from '@tanstack/react-query';
import { useEffect, useState, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { SessionSearchItem, SessionSearchOwner } from '../../api/types';
import {
  Badge,
  Button,
  ContextMenu,
  EmptyState,
  FilterBar,
  Select,
  Skeleton,
  TextField,
  useContextMenu,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { apiErrorText } from './errors';
import { sessionPath } from './links';
import { snippetParts } from './snippet';
import styles from './ContentSearch.module.css';

const PAGE = 20;
const MIN_LENGTH = 2;
const DEBOUNCE_MS = 300;

const OWNER_LABEL = {
  all: 'sessionSearch.ownerAll',
  mine: 'sessionSearch.ownerMine',
  shared: 'sessionSearch.ownerShared',
} as const satisfies Record<SessionSearchOwner, string>;

function useDebounced<T>(value: T, delay: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

/** Where a hit leads: the session, scrolled to the message. */
export const hitPath = (hit: SessionSearchItem) =>
  `${sessionPath(hit.session_id)}#message-${hit.message_id}`;

function Snippet({ text }: { text: string }) {
  return (
    <p className={styles.snippet}>
      {snippetParts(text).map((part, index) =>
        part.marked ? (
          <mark key={index} className={styles.mark}>
            {part.text}
          </mark>
        ) : (
          part.text
        ),
      )}
    </p>
  );
}

interface Props {
  search: string;
  onSearchChange: (value: string) => void;
  /** The "Titoli / Contenuto" switch, placed above the bar. */
  modeSwitch: ReactNode;
}

/** The "Contenuto" mode of the sessions list: full-text hits in questions and answers. */
export function ContentSearch({ search, onSearchChange, modeSwitch }: Props) {
  const navigate = useNavigate();
  const toast = useToast();
  const [owner, setOwner] = useState<SessionSearchOwner>('all');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const menu = useContextMenu<SessionSearchItem>();

  const typed = search.trim();
  const q = useDebounced(typed, DEBOUNCE_MS);
  const enabled = q.length >= MIN_LENGTH;
  const params = { q, owner, ...(from ? { from } : {}), ...(to ? { to } : {}) };

  const results = useInfiniteQuery({
    queryKey: queryKeys.sessionSearch(params),
    queryFn: ({ pageParam, signal }) =>
      sessionsApi.search({ ...params, limit: PAGE, offset: pageParam }, { signal }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = pages.reduce((count, page) => count + page.items.length, 0);
      return last.items.length > 0 && loaded < last.total ? loaded : undefined;
    },
    enabled,
    retry: false,
  });

  const hits = results.data?.pages.flatMap((page) => page.items) ?? [];
  const total = results.data?.pages[0]?.total ?? 0;
  const waiting = typed.length >= MIN_LENGTH && (typed !== q || results.isPending);

  const absolute = (hit: SessionSearchItem) => `${window.location.origin}${hitPath(hit)}`;
  const items = (hit: SessionSearchItem) => [
    {
      id: 'open',
      label: t('sessionSearch.open'),
      shortcut: t('resources.menu.enterKey'),
      onSelect: () => void navigate(hitPath(hit)),
    },
    {
      id: 'new-tab',
      label: t('sessionSearch.openNewTab'),
      onSelect: () => {
        window.open(absolute(hit), '_blank', 'noopener');
      },
    },
    {
      id: 'copy',
      label: t('sessionSearch.copyLink'),
      onSelect: () => {
        void (async () => {
          try {
            await navigator.clipboard.writeText(absolute(hit));
            toast.show(t('sessionSearch.linkCopied'));
          } catch {
            toast.show(t('sessionSearch.copyFailed'));
          }
        })();
      },
    },
  ];

  const active = [
    ...(owner !== 'all'
      ? [
          {
            id: 'owner',
            label: t('sessionSearch.activeOwner', { owner: t(OWNER_LABEL[owner]) }),
            onRemove: () => setOwner('all'),
          },
        ]
      : []),
    ...(from
      ? [
          {
            id: 'from',
            label: t('sessionSearch.activeFrom', { date: from }),
            onRemove: () => setFrom(''),
          },
        ]
      : []),
    ...(to
      ? [{ id: 'to', label: t('sessionSearch.activeTo', { date: to }), onRemove: () => setTo('') }]
      : []),
  ];

  let body: ReactNode;
  if (typed.length < MIN_LENGTH) {
    body = <p className={styles.hint}>{t('sessionSearch.hint')}</p>;
  } else if (waiting) {
    body = (
      <div aria-busy="true" className={styles.loading}>
        <span role="status" className="sr-only">
          {t('sessionSearch.searching')}
        </span>
        <Skeleton className={styles.skeleton} />
        <Skeleton className={styles.skeleton} />
      </div>
    );
  } else if (results.isError) {
    body = (
      <div role="alert" className={styles.error}>
        <p>{apiErrorText(results.error)}</p>
        <Button onClick={() => void results.refetch()}>{t('sessionSearch.retry')}</Button>
      </div>
    );
  } else if (hits.length === 0) {
    body = (
      <EmptyState title={t('sessionSearch.empty', { q })}>
        {t('sessionSearch.emptyHint')}
      </EmptyState>
    );
  } else {
    body = (
      <>
        <p className={styles.total} role="status">
          {total === 1 ? t('sessionSearch.totalOne') : t('sessionSearch.total', { count: total })}
        </p>
        <ul className={styles.results} aria-label={t('sessionSearch.list')}>
          {hits.map((hit) => {
            const bound = menu.bind(hit);
            // A result is a link; the row adds the menu, and Enter on the row follows it.
            const rowProps = {
              ...bound,
              tabIndex: 0,
              onKeyDown: (event: React.KeyboardEvent<HTMLElement>) => {
                bound.onKeyDown(event);
                if (event.defaultPrevented) return;
                if (event.key === 'Enter' && event.target === event.currentTarget) {
                  void navigate(hitPath(hit));
                }
              },
            };
            return (
              <li key={hit.message_id} className={styles.result} {...rowProps}>
                <div className={styles.resultHead}>
                  <Link to={hitPath(hit)} className={styles.resultTitle}>
                    {hit.title}
                  </Link>
                  <Badge tone="muted">
                    {t(
                      hit.role === 'user'
                        ? 'sessionSearch.roleUser'
                        : 'sessionSearch.roleAssistant',
                    )}
                  </Badge>
                  <time className={styles.date} dateTime={hit.created_at}>
                    {formatDateTime(hit.created_at)}
                  </time>
                </div>
                <Snippet text={hit.snippet} />
              </li>
            );
          })}
        </ul>
        {results.hasNextPage ? (
          <div className={styles.more}>
            <Button
              loading={results.isFetchingNextPage}
              onClick={() => void results.fetchNextPage()}
            >
              {t('sessionSearch.more')}
            </Button>
          </div>
        ) : null}
      </>
    );
  }

  return (
    <>
      <div className={styles.bar}>
        {modeSwitch}
        <div className={styles.barSearch}>
          <FilterBar
            searchLabel={t('sessionSearch.search')}
            placeholder={t('sessionSearch.placeholder')}
            search={search}
            onSearchChange={onSearchChange}
            active={active}
            onClear={() => {
              setOwner('all');
              setFrom('');
              setTo('');
            }}
            filters={
              <div className={styles.filters}>
                <Select
                  label={t('sessionSearch.owner')}
                  value={owner}
                  onChange={(event) => setOwner(event.target.value as SessionSearchOwner)}
                  options={[
                    { value: 'all', label: t('sessionSearch.ownerAll') },
                    { value: 'mine', label: t('sessionSearch.ownerMine') },
                    { value: 'shared', label: t('sessionSearch.ownerShared') },
                  ]}
                />
                <TextField
                  type="date"
                  label={t('sessionSearch.from')}
                  value={from}
                  max={to || undefined}
                  onChange={(event) => setFrom(event.target.value)}
                />
                <TextField
                  type="date"
                  label={t('sessionSearch.to')}
                  value={to}
                  min={from || undefined}
                  onChange={(event) => setTo(event.target.value)}
                />
              </div>
            }
          />
        </div>
      </div>
      {body}
      <ContextMenu menu={menu} label={t('sessionSearch.menuLabel')} items={items} />
    </>
  );
}
