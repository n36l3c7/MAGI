import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { ChatSession, SessionListParams } from '../../api/types';
import {
  Badge,
  Button,
  DataTable,
  Dialog,
  EmptyState,
  FormError,
  Menu,
  Icon,
  PageHeader,
  Pagination,
  Select,
  Skeleton,
  Switch,
  TextField,
  useToast,
  type Column,
  LinkButton,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { apiErrorText } from './errors';
import { newSessionPath, sessionPath } from './links';
import styles from './SessionListPage.module.css';

const PAGE_SIZE = 20;
type Scope = NonNullable<SessionListParams['scope']>;

export function SessionListPage() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [scope, setScope] = useState<Scope>('all');
  const [archived, setArchived] = useState(false);
  const [offset, setOffset] = useState(0);
  const [renaming, setRenaming] = useState<ChatSession | null>(null);
  const [deleting, setDeleting] = useState<ChatSession | null>(null);

  const params: SessionListParams = {
    scope,
    include_archived: archived,
    limit: PAGE_SIZE,
    offset,
  };
  const list = useQuery({
    queryKey: queryKeys.sessionList(params),
    queryFn: ({ signal }) => sessionsApi.list(params, { signal }),
    placeholderData: (previous) => previous,
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
  const archive = useMutation({
    mutationFn: (session: ChatSession) =>
      sessionsApi.update(session.id, { archived: session.archived_at === null }),
    onSuccess: (updated) => {
      toast.show(
        t(updated.archived_at ? 'sessions.list.archivedToast' : 'sessions.list.restoredToast'),
      );
      return refresh();
    },
    onError: (error) => toast.show(apiErrorText(error)),
  });

  const filtered = scope !== 'all' || archived;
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
      render: (s) =>
        s.owned ? (
          <Menu
            label={t('sessions.list.actionsFor', { title: s.title })}
            trigger={<Icon name="more" size={20} />}
            alignEnd
            items={[
              { id: 'rename', label: t('sessions.list.rename'), onSelect: () => setRenaming(s) },
              {
                id: 'archive',
                label: t(s.archived_at ? 'sessions.list.restore' : 'sessions.list.archive'),
                onSelect: () => archive.mutate(s),
              },
              {
                id: 'delete',
                label: t('sessions.list.delete'),
                separated: true,
                onSelect: () => setDeleting(s),
              },
            ]}
          />
        ) : null,
    },
  ];

  const header = (
    <PageHeader
      title={t('sessions.list.title')}
      actions={
        <LinkButton to={newSessionPath} variant="primary">
          {t('sessions.list.new')}
        </LinkButton>
      }
    />
  );

  if (list.isPending) {
    return (
      <>
        {header}
        <div aria-busy="true" className={styles.skeleton}>
          <Skeleton className={styles.skeletonRow} />
          <Skeleton className={styles.skeletonRow} />
          <Skeleton className={styles.skeletonRow} />
        </div>
      </>
    );
  }
  if (list.isError) {
    return (
      <>
        {header}
        <div role="alert" className={styles.error}>
          <p>{apiErrorText(list.error)}</p>
          <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
        </div>
      </>
    );
  }

  const { items, total } = list.data;
  if (total === 0 && !filtered) {
    return (
      <>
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
      </>
    );
  }

  return (
    <>
      {header}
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
      <DataTable
        caption={t('sessions.list.caption')}
        columns={columns}
        rows={items}
        getRowKey={(s) => s.id}
        empty={t('sessions.list.noMatches')}
      />
      <Pagination total={total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />

      <RenameDialog
        session={renaming}
        onClose={() => setRenaming(null)}
        onDone={() => {
          setRenaming(null);
          void refresh();
        }}
      />
      <DeleteDialog
        session={deleting}
        onClose={() => setDeleting(null)}
        onDone={() => {
          setDeleting(null);
          toast.show(t('sessions.list.deletedToast'));
          void refresh();
        }}
      />
    </>
  );
}

function RenameDialog({
  session,
  onClose,
  onDone,
}: {
  session: ChatSession | null;
  onClose: () => void;
  onDone: () => void;
}) {
  return (
    <Dialog open={session !== null} onClose={onClose} title={t('sessions.list.renameTitle')}>
      {session ? (
        <RenameForm key={session.id} session={session} onClose={onClose} onDone={onDone} />
      ) : null}
    </Dialog>
  );
}

function RenameForm({
  session,
  onClose,
  onDone,
}: {
  session: ChatSession;
  onClose: () => void;
  onDone: () => void;
}) {
  const [title, setTitle] = useState(session.title);
  const rename = useMutation({
    mutationFn: () => sessionsApi.update(session.id, { title: title.trim() }),
    onSuccess: onDone,
  });
  const empty = title.trim() === '';
  return (
    <form
      className={styles.form}
      onSubmit={(event) => {
        event.preventDefault();
        if (!empty) rename.mutate();
      }}
    >
      <TextField
        label={t('sessions.list.titleField')}
        value={title}
        maxLength={300}
        onChange={(event) => setTitle(event.target.value)}
      />
      <FormError>{rename.isError ? apiErrorText(rename.error) : null}</FormError>
      <div className={styles.buttons}>
        <Button onClick={onClose}>{t('common.cancel')}</Button>
        <Button type="submit" variant="primary" loading={rename.isPending} disabled={empty}>
          {t('common.save')}
        </Button>
      </div>
    </form>
  );
}

function DeleteDialog({
  session,
  onClose,
  onDone,
}: {
  session: ChatSession | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const remove = useMutation({
    mutationFn: (id: string) => sessionsApi.remove(id),
    onSuccess: onDone,
  });
  return (
    <Dialog
      open={session !== null}
      onClose={onClose}
      title={t('sessions.list.deleteTitle')}
      footer={
        <>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            variant="danger"
            loading={remove.isPending}
            onClick={() => session && remove.mutate(session.id)}
          >
            {t('sessions.list.deleteConfirm')}
          </Button>
        </>
      }
    >
      <p>{t('sessions.list.deleteBody', { title: session?.title ?? '' })}</p>
      <FormError>{remove.isError ? apiErrorText(remove.error) : null}</FormError>
    </Dialog>
  );
}
