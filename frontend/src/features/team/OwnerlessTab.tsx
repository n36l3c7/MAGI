import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { queryKeys } from '../../api/keys';
import { sessionsApi } from '../../api/resources';
import type { OwnerlessSession } from '../../api/types';
import {
  Button,
  ConfirmDialog,
  ContextMenu,
  DataTable,
  Pagination,
  RouteProgress,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDate, formatNumber } from '../../lib/format';
import { apiErrorText } from '../sessions/errors';

const PAGE_SIZE = 20;

/** Sessions of deleted users that nobody took over: they can only be deleted. */
export function OwnerlessTab() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const menu = useContextMenu<OwnerlessSession>();
  const [offset, setOffset] = useState(0);
  const [deleting, setDeleting] = useState<OwnerlessSession | null>(null);
  const params = { limit: PAGE_SIZE, offset };
  const list = useQuery({
    queryKey: queryKeys.ownerlessSessions(params),
    queryFn: ({ signal }) => sessionsApi.ownerless(params, { signal }),
    placeholderData: (previous) => previous,
  });

  const copy = async (session: OwnerlessSession) => {
    try {
      await navigator.clipboard.writeText(session.id);
      toast.show(t('team.audit.copied'));
    } catch {
      toast.show(t('team.audit.copyFailed'));
    }
  };
  const items = (session: OwnerlessSession): MenuItem[] => [
    { id: 'copy', label: t('team.ownerless.copyId'), onSelect: () => void copy(session) },
    {
      id: 'delete',
      label: t('common.delete'),
      separated: true,
      danger: true,
      onSelect: () => setDeleting(session),
    },
  ];

  const columns: Column<OwnerlessSession>[] = [
    { key: 'id', header: t('team.ownerless.session'), mono: true, render: (s) => s.id },
    {
      key: 'members',
      header: t('team.ownerless.members'),
      align: 'right',
      mono: true,
      render: (s) => formatNumber(s.members),
    },
    {
      key: 'messages',
      header: t('team.ownerless.messages'),
      align: 'right',
      mono: true,
      render: (s) => formatNumber(s.messages),
    },
    {
      key: 'archived',
      header: t('team.ownerless.archived'),
      mono: true,
      render: (s) => (s.archived_at ? formatDate(s.archived_at) : t('common.none')),
    },
    {
      key: 'actions',
      header: <span className="sr-only">{t('team.ownerless.actions')}</span>,
      align: 'right',
      render: (s) => (
        <Button
          size="sm"
          variant="danger"
          aria-label={t('team.ownerless.deleteOf', { id: s.id })}
          onClick={() => setDeleting(s)}
        >
          {t('common.delete')}
        </Button>
      ),
    },
  ];

  if (list.isPending) return <RouteProgress section={t('team.tabs.ownerless')} />;
  if (list.isError) {
    return (
      <div role="alert" className="stack">
        <p>{apiErrorText(list.error)}</p>
        <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
      </div>
    );
  }

  return (
    <div className="stack">
      <DataTable
        caption={t('team.ownerless.caption')}
        columns={columns}
        rows={list.data.items}
        getRowKey={(s) => s.id}
        getRowProps={(s) => ({ ...menu.bind(s), tabIndex: 0 })}
        empty={t('team.ownerless.empty')}
      />
      <Pagination total={list.data.total} limit={PAGE_SIZE} offset={offset} onChange={setOffset} />
      <ContextMenu menu={menu} label={t('team.ownerless.menuLabel')} items={items} />
      {deleting ? (
        <ConfirmDialog
          title={t('team.ownerless.deleteTitle')}
          objectName={deleting.id}
          confirmLabel={t('common.delete')}
          danger
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await sessionsApi.remove(deleting.id);
            // The last row of a page gone: step back to the one before.
            if (list.data.items.length === 1 && offset > 0) setOffset(offset - PAGE_SIZE);
            await queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
          }}
          errorMessage={apiErrorText}
        >
          <p>{t('team.ownerless.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
