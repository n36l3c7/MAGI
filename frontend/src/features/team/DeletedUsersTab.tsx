import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { usersApi } from '../../api/resources';
import type { DeletedItem, RestoreRequest, UserDeletion } from '../../api/types';
import {
  Button,
  Card,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  Pagination,
  Select,
  Skeleton,
  TextArea,
  TextField,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatBytes, formatDate, formatDateTime, formatNumber } from '../../lib/format';
import { useRoleList } from './hooks';
import { useIdentity } from './identity';
import { teamErrorMessage } from './messages';
import styles from './Team.module.css';
import { TemporaryPasswordDialog } from './TemporaryPasswordDialog';

const PAGE_SIZE = 25;
/** One request: every request for the items is written in the audit log. */
const ITEMS_LIMIT = 200;

/** Metadata of what is kept. There is no content and no download. */
function KeptItems({ user }: { user: UserDeletion }) {
  const params = { limit: ITEMS_LIMIT };
  const items = useQuery({
    // Outside `users`: reloading the list must not ask (and audit) again.
    queryKey: ['deletion-items', user.user_id, params],
    queryFn: ({ signal }) => usersApi.deletionItems(user.user_id, params, { signal }),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const columns: Column<DeletedItem>[] = [
    {
      key: 'title',
      header: t('team.deleted.title'),
      render: (i) => (
        <span className={styles.stacked}>
          {i.title}
          {i.trashed ? <span className={styles.muted}>{t('team.deleted.trashed')}</span> : null}
        </span>
      ),
    },
    {
      key: 'kind',
      header: t('team.deleted.kind'),
      render: (i) => t(`team.deleted.kinds.${i.kind}`),
    },
    {
      key: 'size',
      header: t('team.deleted.size'),
      align: 'right',
      mono: true,
      render: (i) => (i.size === null ? '—' : formatBytes(i.size)),
    },
    {
      key: 'created',
      header: t('team.deleted.created'),
      mono: true,
      render: (i) => formatDate(i.created_at),
    },
    {
      key: 'updated',
      header: t('team.deleted.updated'),
      mono: true,
      render: (i) => formatDate(i.updated_at),
    },
  ];
  const data = items.data;
  const name = t('team.deleted.listCaption', { name: user.display_name });
  return (
    <Card title={name} aria-label={name}>
      <p className={styles.muted}>{t('team.deleted.listNote')}</p>
      {items.isPending ? <Skeleton className={styles.skeleton} /> : null}
      {items.isError ? <p role="alert">{teamErrorMessage(items.error)}</p> : null}
      {data ? (
        <>
          {data.total > data.items.length ? (
            <p className={styles.muted}>
              {t('team.deleted.partial', { shown: data.items.length, total: data.total })}
            </p>
          ) : null}
          <DataTable
            caption={name}
            columns={columns}
            rows={data.items}
            getRowKey={(i) => `${i.kind}-${i.id}`}
          />
        </>
      ) : null}
    </Card>
  );
}

/** Asks for the restore or, where one person is enough, does it. */
function RestoreDialog({
  user,
  onClose,
  onRestored,
}: {
  user: UserDeletion;
  onClose: () => void;
  onRestored: (password: string) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const { roles } = useRoleList();
  const [username, setUsername] = useState(user.username);
  const [roleId, setRoleId] = useState(user.role_id ?? '');
  const identity = useIdentity(user.mfa_required);
  const asks = user.restore_needs_approval;
  return (
    <ConfirmDialog
      title={t(asks ? 'team.deleted.request.askTitle' : 'team.deleted.restoreTitle', {
        name: user.display_name,
      })}
      confirmLabel={t(asks ? 'team.deleted.request.ask' : 'team.deleted.restore')}
      objectName={user.username}
      confirmDisabled={!username.trim() || !roleId || identity.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        identity.clear();
        const result = await usersApi.restore(user.user_id, {
          ...identity.body,
          ...(username.trim() !== user.username ? { username: username.trim() } : {}),
          ...(roleId !== user.role_id ? { role_id: roleId } : {}),
        });
        // The rule may have changed since the list was read: the answer says what happened.
        if ('temporary_password' in result) onRestored(result.temporary_password);
        else toast.show(t('team.deleted.request.asked'));
        await client.invalidateQueries({ queryKey: ['users'] });
        await client.invalidateQueries({ queryKey: ['roles'] });
      }}
    >
      {asks ? <p>{t('team.deleted.request.askBody')}</p> : null}
      {asks && user.second_approver_available === false ? (
        <p role="note">{t('team.deleted.request.onlyYou')}</p>
      ) : null}
      <p>{t('team.deleted.restoreBody')}</p>
      <p>{t('team.deleted.notRestored')}</p>
      <TextField
        label={t('team.deleted.username')}
        mono
        autoComplete="off"
        value={username}
        onChange={(e) => setUsername(e.target.value)}
      />
      <Select
        label={t('team.deleted.role')}
        placeholder={t('team.deleted.rolePlaceholder')}
        value={roleId}
        options={(roles ?? []).map((r) => ({ value: r.id, label: r.name }))}
        onValueChange={setRoleId}
      />
      {identity.field}
    </ConfirmDialog>
  );
}

/** Approves or rejects the request of somebody else, as it was when the dialog opened. */
function DecisionDialog({
  user,
  request,
  approve,
  onClose,
  onRestored,
}: {
  user: UserDeletion;
  request: RestoreRequest;
  approve: boolean;
  onClose: () => void;
  onRestored: (password: string) => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const [reason, setReason] = useState('');
  const identity = useIdentity(user.mfa_required);
  const name = { name: user.display_name };
  return (
    <ConfirmDialog
      title={t(
        approve ? 'team.deleted.request.approveTitle' : 'team.deleted.request.rejectTitle',
        name,
      )}
      confirmLabel={t(
        approve ? 'team.deleted.request.approveConfirm' : 'team.deleted.request.reject',
      )}
      objectName={request.username}
      confirmDisabled={identity.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        identity.clear();
        const body = { ...identity.body, request_id: request.id };
        try {
          if (approve) {
            const restored = await usersApi.approveRestore(user.user_id, body);
            onRestored(restored.temporary_password);
          } else {
            await usersApi.rejectRestore(user.user_id, {
              ...body,
              ...(reason.trim() ? { reason: reason.trim() } : {}),
            });
            toast.show(t('team.deleted.request.rejected'));
          }
        } finally {
          // A refusal may have ended the request too.
          void client.invalidateQueries({ queryKey: ['users'] });
        }
        if (approve) await client.invalidateQueries({ queryKey: ['roles'] });
      }}
    >
      <p>
        {t(approve ? 'team.deleted.request.approveBody' : 'team.deleted.request.rejectBody', {
          requester: request.requested_by_name,
        })}
      </p>
      <p>
        {t('team.deleted.request.gets', {
          username: request.username,
          role: request.role_name ?? t('team.deleted.request.noRole'),
        })}
      </p>
      {approve ? null : (
        <TextArea
          label={t('team.deleted.request.reason')}
          maxLength={500}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      )}
      {identity.field}
    </ConfirmDialog>
  );
}

/** Where the restore of a user stands: who asked and until when, or who refused. */
function RestoreState({ user }: { user: UserDeletion }) {
  const { restore_request: request, restore_rejection: rejection } = user;
  const alone = user.restore_needs_approval && user.second_approver_available === false;
  if (!request && !rejection && !alone) return '—';
  return (
    <span className={styles.stacked}>
      {request ? (
        <>
          <span>{t('team.deleted.request.by', { name: request.requested_by_name })}</span>
          <span className={styles.muted}>
            {formatDateTime(request.requested_at)},{' '}
            {t('team.deleted.request.expires', { date: formatDateTime(request.expires_at) })}
          </span>
          {!request.mine && !request.may_decide ? (
            <span className={styles.muted}>{t('team.deleted.request.notNow')}</span>
          ) : null}
        </>
      ) : null}
      {rejection ? (
        <>
          <span>
            {t('team.deleted.request.rejectedBy', {
              name: rejection.rejected_by_name ?? t('common.deletedUser'),
            })}
          </span>
          {rejection.reason ? <span className={styles.muted}>{rejection.reason}</span> : null}
        </>
      ) : null}
      {alone ? <span className={styles.muted}>{t('team.deleted.request.onlyYou')}</span> : null}
    </span>
  );
}

function PurgeDialog({
  user,
  onClose,
  onPurged,
}: {
  user: UserDeletion;
  onClose: () => void;
  onPurged: () => void;
}) {
  const client = useQueryClient();
  const toast = useToast();
  const identity = useIdentity(user.mfa_required);
  return (
    <ConfirmDialog
      title={t('team.deleted.purgeTitle', { name: user.display_name })}
      confirmLabel={t('team.deleted.purge')}
      danger
      objectName={user.username}
      confirmDisabled={identity.missing}
      errorMessage={teamErrorMessage}
      onClose={onClose}
      onConfirm={async () => {
        identity.clear();
        await usersApi.purge(user.user_id, identity.body);
        onPurged();
        toast.show(t('team.deleted.purged'));
        await client.invalidateQueries({ queryKey: ['users'] });
      }}
    >
      <p>{t('team.deleted.purgeBody')}</p>
      {identity.field}
    </ConfirmDialog>
  );
}

interface RestoreAction {
  id: string;
  label: string;
  /** Its accessible name, with the user. */
  name: string;
  run: () => void;
}
type ActionKind = 'restore' | 'approve' | 'reject' | 'purge';

/** Deleted accounts whose personal material is still kept, the first to be purged first. */
export function DeletedUsersTab() {
  const menu = useContextMenu<UserDeletion>();
  const [offset, setOffset] = useState(0);
  const [openId, setOpenId] = useState<string | null>(null);
  const client = useQueryClient();
  const toast = useToast();
  const [action, setAction] = useState<{ kind: ActionKind; user: UserDeletion } | null>(null);
  const [withdrawing, setWithdrawing] = useState<string | null>(null);
  const [reveal, setReveal] = useState<{ name: string; password: string } | null>(null);
  const params = { limit: PAGE_SIZE, offset };
  const list = useQuery({
    queryKey: ['users', 'deletions', params],
    queryFn: ({ signal }) => usersApi.deletions(params, { signal }),
    retry: false,
  });
  const opened = list.data?.items.find((u) => u.user_id === openId) ?? null;
  const gone = () => {
    setOpenId(null);
    if (list.data?.items.length === 1 && offset > 0) setOffset(offset - PAGE_SIZE);
  };

  const restored = (u: UserDeletion, password: string) => {
    setReveal({ name: u.display_name, password });
    gone();
  };

  const toggle = (u: UserDeletion) => setOpenId((id) => (id === u.user_id ? null : u.user_id));
  // Without the right to restore somebody there is nothing to see or do about them.
  const locked = (u: UserDeletion) => u.item_count === null;
  const withdraw = async (u: UserDeletion) => {
    setWithdrawing(u.user_id);
    try {
      await usersApi.withdrawRestore(u.user_id);
      toast.show(t('team.deleted.request.withdrawn'));
    } catch (error) {
      toast.show(teamErrorMessage(error));
    } finally {
      setWithdrawing(null);
      void client.invalidateQueries({ queryKey: ['users'] });
    }
  };
  /** What can be done about the restore of a user: the same in the row and in the menu. */
  const restoreActions = (u: UserDeletion): RestoreAction[] => {
    const name = { name: u.display_name };
    const request = u.restore_request;
    const found: RestoreAction[] = [];
    if (request?.may_decide) {
      found.push(
        {
          id: 'approve',
          label: t('team.deleted.request.approve'),
          name: t('team.deleted.request.approveOf', name),
          run: () => setAction({ kind: 'approve', user: u }),
        },
        {
          id: 'reject',
          label: t('team.deleted.request.reject'),
          name: t('team.deleted.request.rejectOf', name),
          run: () => setAction({ kind: 'reject', user: u }),
        },
      );
    }
    if (request?.mine) {
      found.push({
        id: 'withdraw',
        label: t('team.deleted.request.withdraw'),
        name: t('team.deleted.request.withdrawOf', name),
        run: () => void withdraw(u),
      });
    }
    if (!request || !u.restore_needs_approval) {
      const asks = u.restore_needs_approval;
      found.push({
        id: 'restore',
        label: t(asks ? 'team.deleted.request.ask' : 'team.deleted.restore'),
        name: t(asks ? 'team.deleted.request.askOf' : 'team.deleted.restoreOf', name),
        run: () => setAction({ kind: 'restore', user: u }),
      });
    }
    return found;
  };
  const items = (u: UserDeletion): MenuItem[] => [
    {
      id: 'items',
      label: t(openId === u.user_id ? 'team.deleted.hide' : 'team.deleted.show'),
      onSelect: () => toggle(u),
    },
    ...restoreActions(u).map((a) => ({ id: a.id, label: a.label, onSelect: a.run })),
    {
      id: 'purge',
      label: t('team.deleted.purge'),
      separated: true,
      danger: true,
      onSelect: () => setAction({ kind: 'purge', user: u }),
    },
  ];

  const columns: Column<UserDeletion>[] = [
    {
      key: 'user',
      header: t('team.deleted.user'),
      render: (u) => (
        <span className={styles.stacked}>
          <strong>{u.display_name}</strong>
          <span className={styles.mono}>{u.username}</span>
        </span>
      ),
    },
    {
      key: 'deleted',
      header: t('team.deleted.deletedAt'),
      render: (u) => (
        <span className={styles.stacked}>
          {formatDateTime(u.deleted_at)}
          {u.deleted_by_name ? (
            <span className={styles.muted}>
              {t('team.deleted.by', { name: u.deleted_by_name })}
            </span>
          ) : null}
        </span>
      ),
    },
    { key: 'purge', header: t('team.deleted.purgeAt'), render: (u) => formatDateTime(u.purge_at) },
    {
      key: 'count',
      header: t('team.deleted.items'),
      align: 'right',
      mono: true,
      render: (u) => (u.item_count === null ? '—' : formatNumber(u.item_count)),
    },
    {
      key: 'bytes',
      header: t('team.deleted.totalSize'),
      align: 'right',
      mono: true,
      render: (u) => (u.total_bytes === null ? '—' : formatBytes(u.total_bytes)),
    },
    {
      key: 'restore',
      header: t('team.deleted.request.column'),
      render: (u) => (locked(u) ? '—' : <RestoreState user={u} />),
    },
    {
      key: 'actions',
      header: t('team.deleted.actions'),
      render: (u) => {
        if (locked(u)) return '—';
        const name = { name: u.display_name };
        const open = openId === u.user_id;
        return (
          <span className={styles.row}>
            <Button
              size="sm"
              aria-expanded={open}
              aria-label={t(open ? 'team.deleted.hideOf' : 'team.deleted.showOf', name)}
              onClick={() => toggle(u)}
            >
              {t(open ? 'team.deleted.hide' : 'team.deleted.show')}
            </Button>
            {restoreActions(u).map((a) => (
              <Button
                key={a.id}
                size="sm"
                aria-label={a.name}
                loading={a.id === 'withdraw' && withdrawing === u.user_id}
                onClick={a.run}
              >
                {a.label}
              </Button>
            ))}
            <Button
              size="sm"
              variant="danger"
              aria-label={t('team.deleted.purgeOf', name)}
              onClick={() => setAction({ kind: 'purge', user: u })}
            >
              {t('team.deleted.purge')}
            </Button>
          </span>
        );
      },
    },
  ];

  return (
    <div className="stack">
      {list.isLoading ? <Skeleton className={styles.skeleton} /> : null}
      {list.isError ? (
        <div role="alert" className="stack">
          <p>{teamErrorMessage(list.error)}</p>
          <div className={styles.row}>
            <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
          </div>
        </div>
      ) : null}
      {list.data ? (
        <>
          <DataTable
            caption={t('team.deleted.caption')}
            columns={columns}
            rows={list.data.items}
            getRowKey={(u) => u.user_id}
            getRowProps={(u) => ({ ...menu.bind(u, { disabled: locked(u) }), tabIndex: 0 })}
            empty={t('team.deleted.empty')}
          />
          <Pagination
            total={list.data.total}
            limit={PAGE_SIZE}
            offset={offset}
            onChange={setOffset}
          />
        </>
      ) : null}
      {opened ? <KeptItems key={opened.user_id} user={opened} /> : null}
      <ContextMenu menu={menu} label={t('team.deleted.menuLabel')} items={items} />
      {action?.kind === 'restore' ? (
        <RestoreDialog
          user={action.user}
          onClose={() => setAction(null)}
          onRestored={(password) => restored(action.user, password)}
        />
      ) : null}
      {(action?.kind === 'approve' || action?.kind === 'reject') && action.user.restore_request ? (
        <DecisionDialog
          user={action.user}
          request={action.user.restore_request}
          approve={action.kind === 'approve'}
          onClose={() => setAction(null)}
          onRestored={(password) => restored(action.user, password)}
        />
      ) : null}
      {action?.kind === 'purge' ? (
        <PurgeDialog user={action.user} onClose={() => setAction(null)} onPurged={gone} />
      ) : null}
      {reveal ? (
        <TemporaryPasswordDialog
          mode="reset"
          displayName={reveal.name}
          password={reveal.password}
          onDone={() => setReveal(null)}
        />
      ) : null}
    </div>
  );
}
