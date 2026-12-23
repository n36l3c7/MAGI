import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState, type FormEvent, type HTMLAttributes } from 'react';
import { nikApi, type NikAccount } from '../../api/integrations';
import type { Page } from '../../api/types';
import { queryKeys } from '../../api/keys';
import {
  Badge,
  Button,
  Card,
  ContextMenu,
  DataTable,
  FormError,
  Pagination,
  TextField,
  useContextMenu,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { useDebounced } from '../../lib/useDebounced';
import { useSubmit } from '../auth/useSubmit';
import { useCopy } from '../sessions/useCopy';
import { nikErrorText } from './errors';
import styles from './Integrations.module.css';

const PAGE_SIZE = 25;

/** The members of MAGI, their name in Nik and whether it exists there. */
export function AccountsCard() {
  const client = useQueryClient();
  const copy = useCopy();
  const menu = useContextMenu<NikAccount>();
  const [search, setSearch] = useState('');
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<string | null>(null);
  const q = useDebounced(search.trim().slice(0, 150), 250);
  const params = { limit: PAGE_SIZE, offset, ...(q ? { q } : {}) };
  const list = useQuery({
    queryKey: queryKeys.nikAccountList(params),
    queryFn: ({ signal }) => nikApi.accounts(params, { signal }),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const save = useSubmit(async (userId: string, name: string | null) => {
    await nikApi.setAccount(userId, name);
    setEditing(null);
    await client.invalidateQueries({ queryKey: queryKeys.nikAccounts });
  });
  // One person asked again, not the whole page.
  const recheck = useSubmit(async (userId: string) => {
    const found = (await nikApi.accounts({ user_id: userId })).items[0];
    if (!found) return;
    client.setQueriesData<Page<NikAccount>>({ queryKey: queryKeys.nikAccounts }, (page) =>
      page ? { ...page, items: page.items.map((a) => (a.user_id === userId ? found : a)) } : page,
    );
  });
  const edit = (account: NikAccount) => {
    save.clearError();
    setEditing(account.user_id);
  };

  const items = (account: NikAccount): MenuItem[] => [
    { id: 'edit', label: t('integrations.accounts.edit'), onSelect: () => edit(account) },
    {
      id: 'reset',
      label: t('integrations.accounts.reset'),
      disabled: !account.mapped,
      onSelect: () => void save.run(account.user_id, null),
    },
    {
      id: 'recheck',
      label: t('integrations.accounts.recheck'),
      onSelect: () => void recheck.run(account.user_id),
    },
    {
      id: 'copy',
      label: t('integrations.accounts.copy'),
      separated: true,
      onSelect: () => copy(account.external_username),
    },
  ];

  const columns: Column<NikAccount>[] = [
    {
      key: 'user',
      header: t('integrations.accounts.user'),
      render: (a) => (
        <>
          <strong>{a.display_name}</strong> <code className={styles.mono}>{a.username}</code>{' '}
          {a.is_service_user ? <Badge>{t('integrations.accounts.serviceUser')}</Badge> : null}
          {a.active ? null : <Badge tone="muted">{t('integrations.accounts.inactive')}</Badge>}
        </>
      ),
    },
    {
      key: 'external',
      header: t('integrations.accounts.external'),
      render: (a) =>
        editing === a.user_id ? (
          <NameEditor
            account={a}
            pending={save.pending}
            onSave={(name) => void save.run(a.user_id, name)}
            onCancel={() => setEditing(null)}
          />
        ) : (
          <>
            <span className={styles.mono}>{a.external_username}</span>{' '}
            {a.mapped ? <Badge tone="muted">{t('integrations.accounts.mapped')}</Badge> : null}
          </>
        ),
    },
    {
      key: 'state',
      header: t('integrations.accounts.state'),
      render: (a) => t(`integrations.accounts.states.${a.state}`),
    },
    {
      key: 'actions',
      header: t('integrations.accounts.actions'),
      render: (a) => (
        <span className={styles.row}>
          <Button
            size="sm"
            aria-label={t('integrations.accounts.editFor', { name: a.display_name })}
            onClick={() => edit(a)}
          >
            {t('integrations.accounts.edit')}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            aria-label={t('integrations.accounts.recheckFor', { name: a.display_name })}
            onClick={() => void recheck.run(a.user_id)}
          >
            {t('integrations.accounts.recheck')}
          </Button>
        </span>
      ),
    },
  ];

  const rowProps = (account: NikAccount): HTMLAttributes<HTMLTableRowElement> => ({
    ...menu.bind(account),
    tabIndex: 0,
  });

  return (
    <Card title={t('integrations.accounts.title')} headingLevel={3}>
      <div className={styles.stack}>
        <TextField
          label={t('integrations.accounts.search')}
          type="search"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
            setOffset(0);
          }}
        />
        <FormError>
          {(save.error ?? recheck.error) ? nikErrorText(save.error ?? recheck.error) : null}
        </FormError>
        {list.isError ? (
          <div role="alert">
            <p>
              {t('integrations.accounts.failed')} {nikErrorText(list.error)}
            </p>
            <Button onClick={() => void list.refetch()}>{t('common.retry')}</Button>
          </div>
        ) : null}
        {list.data ? (
          <>
            <DataTable
              caption={t('integrations.accounts.caption')}
              columns={columns}
              rows={list.data.items}
              getRowKey={(a) => a.user_id}
              getRowProps={rowProps}
              empty={t('integrations.accounts.empty')}
            />
            <Pagination
              total={list.data.total}
              limit={PAGE_SIZE}
              offset={offset}
              onChange={setOffset}
            />
          </>
        ) : null}
      </div>
      <ContextMenu menu={menu} label={t('integrations.accounts.menu')} items={items} />
    </Card>
  );
}

function NameEditor({
  account,
  pending,
  onSave,
  onCancel,
}: {
  account: NikAccount;
  pending: boolean;
  onSave: (name: string | null) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(account.external_username);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    // Empty: back to the MAGI username.
    onSave(name.trim() || null);
  };
  return (
    <form className={styles.row} onSubmit={submit}>
      <TextField
        label={
          <span className="sr-only">
            {t('integrations.accounts.input', { name: account.display_name })}
          </span>
        }
        mono
        maxLength={150}
        value={name}
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus
        onChange={(event) => setName(event.target.value)}
      />
      <Button type="submit" size="sm" loading={pending}>
        {t('integrations.accounts.save')}
      </Button>
      <Button size="sm" variant="ghost" onClick={onCancel}>
        {t('common.cancel')}
      </Button>
    </form>
  );
}
