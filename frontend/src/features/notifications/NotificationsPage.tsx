import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type HTMLAttributes } from 'react';
import {
  NOTIFICATION_KINDS,
  notificationsApi,
  TEAM_SHARED_PREFERENCE,
  type NotificationItem,
  type NotificationPreferences,
} from '../../api/notifications';
import { queryKeys } from '../../api/keys';
import {
  Button,
  Card,
  ContextMenu,
  EmptyState,
  FilterBar,
  Icon,
  Menu,
  PageHeader,
  PageLayout,
  Pagination,
  RouteProgress,
  Select,
  Switch,
  useContextMenu,
  useToast,
} from '../../components';
import { cx } from '../../components/cx';
import { t } from '../../i18n';
import { apiErrorMessage } from '../../lib/errorText';
import { NOTIFICATION_ERROR_CODES, useNotificationActions, useNotificationList } from './hooks';
import { notificationText, relativeTime } from './labels';
import { UnreadMark } from './NotificationBell';
import styles from './Notifications.module.css';

const PAGE_SIZE = 20;
type KindKey =
  | 'session_invited'
  | 'session_level_changed'
  | 'session_owner_changed'
  | 'document_changed'
  | 'document_index_failed'
  | 'feedback_received'
  | 'provider_down'
  | 'evaluation_run_finished'
  | 'budget_warning'
  | 'api_key_expiring'
  | 'run_confirmation_wanted'
  | 'run_answer_wanted'
  | 'run_finished';
type Filter = 'all' | 'unread';

const failure = (error: unknown) =>
  apiErrorMessage(error, {
    codes: NOTIFICATION_ERROR_CODES,
    notFound: 'notifications.loadFailed',
    forbidden: 'common.forbidden',
  });

/** The server's defaults: every switch on (the server sends the real values). */
const defaults = (): NotificationPreferences => ({
  ...(Object.fromEntries(
    NOTIFICATION_KINDS.map((kind) => [kind, true]),
  ) as NotificationPreferences),
  [TEAM_SHARED_PREFERENCE]: true,
});

/** `/notifications`: every notification, with filters, pagination and one switch per kind. */
export function NotificationsPage() {
  const [filter, setFilter] = useState<Filter>('all');
  const [search, setSearch] = useState('');
  const [offset, setOffset] = useState(0);
  const actions = useNotificationActions();
  const menu = useContextMenu<NotificationItem>();
  const list = useNotificationList({
    ...(filter === 'unread' ? { unread: true } : {}),
    limit: PAGE_SIZE,
    offset,
  });

  const needle = search.trim().toLowerCase();
  const items = (list.data?.items ?? []).filter(
    (item) => !needle || notificationText(item).toLowerCase().includes(needle),
  );
  const unreadTotal = list.data?.unread ?? 0;

  const getRowProps = (item: NotificationItem): HTMLAttributes<HTMLLIElement> => menu.bind(item);

  return (
    <PageLayout>
      <PageHeader
        title={t('notifications.title')}
        description={t('notifications.page.description')}
        actions={
          <Button
            disabled={unreadTotal === 0 || actions.readAll.isPending}
            onClick={() => actions.readAll.mutate()}
          >
            {t('notifications.readAll')}
          </Button>
        }
      />
      <FilterBar
        searchLabel={t('notifications.page.search')}
        placeholder={t('notifications.page.searchPlaceholder')}
        search={search}
        onSearchChange={setSearch}
        active={
          filter === 'unread'
            ? [
                {
                  id: 'unread',
                  label: t('notifications.page.unreadChip'),
                  onRemove: () => {
                    setFilter('all');
                    setOffset(0);
                  },
                },
              ]
            : []
        }
        filters={
          <div className={styles.filters}>
            <Select
              label={t('notifications.page.show')}
              value={filter}
              onChange={(event) => {
                setFilter(event.target.value as Filter);
                setOffset(0);
              }}
              options={[
                { value: 'all', label: t('notifications.page.showAll') },
                { value: 'unread', label: t('notifications.page.showUnread') },
              ]}
            />
          </div>
        }
      />

      {list.isPending ? (
        <RouteProgress section={t('notifications.title')} />
      ) : list.isError ? (
        <div role="alert" className={styles.error}>
          <p>{failure(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : items.length === 0 ? (
        <EmptyState>
          {needle
            ? t('notifications.page.noMatches')
            : filter === 'unread'
              ? t('notifications.page.emptyUnread')
              : t('notifications.empty')}
        </EmptyState>
      ) : (
        <ul className={styles.pageList} aria-label={t('notifications.page.list')}>
          {items.map((item) => (
            <li key={item.id} className={cx(styles.row, styles.pageRow)} {...getRowProps(item)}>
              <button type="button" className={styles.rowButton} onClick={() => actions.open(item)}>
                <UnreadMark unread={item.read_at === null} />
                <span className={styles.rowText}>
                  <span className={cx(item.read_at === null && styles.strong)}>
                    {notificationText(item)}
                  </span>
                  <time className={styles.time} dateTime={item.created_at}>
                    {relativeTime(item.created_at)}
                  </time>
                </span>
              </button>
              <div className={styles.rowActions}>
                <Menu
                  label={t('notifications.actionsFor')}
                  trigger={<Icon name="more" size={20} />}
                  alignEnd
                  items={actions.items(item)}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
      {list.data ? (
        <Pagination
          total={list.data.total}
          limit={PAGE_SIZE}
          offset={offset}
          onChange={setOffset}
        />
      ) : null}
      <ContextMenu
        menu={menu}
        label={t('notifications.actions')}
        items={(item) => actions.items(item)}
      />
      <Preferences />
    </PageLayout>
  );
}

/** One switch per kind; the whole map goes to the server with "Salva le preferenze". */
function Preferences() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [draft, setDraft] = useState<NotificationPreferences | null>(null);
  const saved = useQuery({
    queryKey: queryKeys.notificationPreferences,
    queryFn: ({ signal }) => notificationsApi.preferences({ signal }),
    retry: false,
  });
  const current: NotificationPreferences = { ...defaults(), ...saved.data };
  const value = draft ?? current;
  const dirty =
    draft !== null &&
    [...NOTIFICATION_KINDS, TEAM_SHARED_PREFERENCE].some(
      (key) =>
        draft[key as keyof NotificationPreferences] !==
        current[key as keyof NotificationPreferences],
    );

  const save = useMutation({
    mutationFn: (body: NotificationPreferences) => notificationsApi.savePreferences(body),
    onSuccess: (_result, body) => {
      queryClient.setQueryData(queryKeys.notificationPreferences, body);
      setDraft(null);
      toast.show(t('notifications.preferences.saved'));
    },
    onError: (error) => toast.show(failure(error)),
  });

  return (
    <Card title={t('notifications.preferences.title')} headingLevel={2} className={styles.prefs}>
      <p className={styles.description}>{t('notifications.preferences.description')}</p>
      {saved.isError ? (
        <div role="alert">
          <p>{t('notifications.preferences.loadFailed')}</p>
          <Button onClick={() => void saved.refetch()}>{t('common.retry')}</Button>
        </div>
      ) : (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            save.mutate(value);
          }}
        >
          <fieldset className={styles.prefsGroup} disabled={saved.isPending}>
            <legend className={styles.prefsLegend}>{t('notifications.preferences.group')}</legend>
            {NOTIFICATION_KINDS.map((kind) => (
              <Switch
                key={kind}
                label={t(`notifications.kinds.${kind.replace('.', '_') as KindKey}`)}
                checked={value[kind]}
                onChange={(event) => setDraft({ ...value, [kind]: event.target.checked })}
              />
            ))}
            <Switch
              label={t('notifications.teamShared.label')}
              hint={t('notifications.teamShared.hint')}
              checked={value[TEAM_SHARED_PREFERENCE] === true}
              onChange={(event) =>
                setDraft({ ...value, [TEAM_SHARED_PREFERENCE]: event.target.checked })
              }
            />
          </fieldset>
          <div className={styles.prefsActions}>
            <Button type="submit" variant="primary" disabled={!dirty} loading={save.isPending}>
              {t('notifications.preferences.save')}
            </Button>
          </div>
        </form>
      )}
    </Card>
  );
}
