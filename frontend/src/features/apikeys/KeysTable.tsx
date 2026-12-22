import { useState } from 'react';
import type { ApiKey } from '../../api/apiKeys';
import {
  Badge,
  ContextMenu,
  DataTable,
  Icon,
  Menu,
  useContextMenu,
  useToast,
  type Column,
  type MenuItem,
} from '../../components';
import { t } from '../../i18n';
import { formatDateTime } from '../../lib/format';
import { copyText } from '../governance/errors';
import styles from './ApiKeys.module.css';
import { expiryText, keyPrefix, keyStatus } from './keyModel';

interface KeysTableProps {
  keys: readonly ApiKey[];
  caption: string;
  /** Opens the revoke confirmation; omit to hide the action. */
  onRevoke?: (key: ApiKey) => void;
}

function ScopesCell({ keyItem }: { keyItem: ApiKey }) {
  const scopes = keyItem.scopes;
  if (scopes.length === 0) return <Badge mono>{t('apiKeys.scopes.none')}</Badge>;
  return (
    <span className={styles.stacked}>
      <span className={styles.muted}>
        {scopes.length === 1
          ? t('apiKeys.scopes.countOne')
          : t('apiKeys.scopes.count', { count: scopes.length })}
      </span>
      <ul className={styles.scopeTags}>
        {scopes.map((scope) => (
          <li key={scope}>
            <Badge mono tone="muted">
              {scope}
            </Badge>
          </li>
        ))}
      </ul>
    </span>
  );
}

/** Table of keys with the same actions in a row menu and in the context menu. */
export function KeysTable({ keys, caption, onRevoke }: KeysTableProps) {
  const toast = useToast();
  const menu = useContextMenu<ApiKey>();
  const [now] = useState(() => Date.now());

  const copyPrefix = async (key: ApiKey) => {
    const ok = await copyText(keyPrefix(key).replace('…', ''));
    toast.show(t(ok ? 'apiKeys.menu.prefixCopied' : 'apiKeys.menu.copyFailed'));
  };

  const items = (key: ApiKey): MenuItem[] => {
    if (keyStatus(key, now) === 'revoked') return [];
    return [
      {
        id: 'copy-prefix',
        label: t('apiKeys.menu.copyPrefix'),
        onSelect: () => void copyPrefix(key),
      },
      ...(onRevoke
        ? [
            {
              id: 'revoke',
              label: t('apiKeys.menu.revoke'),
              danger: true,
              separated: true,
              onSelect: () => onRevoke(key),
            },
          ]
        : []),
    ];
  };

  const columns: Column<ApiKey>[] = [
    {
      key: 'name',
      header: t('apiKeys.columns.name'),
      render: (k) => (
        <strong className={styles.name} title={k.name}>
          {k.name}
        </strong>
      ),
    },
    {
      key: 'prefix',
      header: t('apiKeys.columns.prefix'),
      render: (k) => <span className={styles.mono}>{keyPrefix(k)}</span>,
    },
    {
      key: 'scopes',
      header: t('apiKeys.columns.scopes'),
      render: (k) => <ScopesCell keyItem={k} />,
    },
    {
      key: 'created',
      header: t('apiKeys.columns.created'),
      render: (k) => formatDateTime(k.created_at),
    },
    {
      key: 'expires',
      header: t('apiKeys.columns.expires'),
      render: (k) => (
        <span className={styles.stacked}>
          <span>{formatDateTime(k.expires_at)}</span>
          {expiryText(k, now) ? <span className={styles.muted}>{expiryText(k, now)}</span> : null}
        </span>
      ),
    },
    {
      key: 'lastUsed',
      header: t('apiKeys.columns.lastUsed'),
      render: (k) =>
        k.last_used_at ? (
          <span>
            {k.last_used_ip
              ? t('apiKeys.lastUsed.from', {
                  date: formatDateTime(k.last_used_at),
                  ip: k.last_used_ip,
                })
              : t('apiKeys.lastUsed.fromUnknown', { date: formatDateTime(k.last_used_at) })}
          </span>
        ) : (
          <span className={styles.muted}>{t('apiKeys.lastUsed.never')}</span>
        ),
    },
    {
      key: 'status',
      header: t('apiKeys.columns.status'),
      render: (k) => (
        <Badge mono tone={keyStatus(k, now) === 'active' ? 'outline' : 'muted'}>
          {t(`apiKeys.status.${keyStatus(k, now)}`)}
        </Badge>
      ),
    },
    {
      key: 'actions',
      header: t('apiKeys.columns.actions'),
      render: (k) =>
        items(k).length === 0 ? null : (
          <Menu
            label={t('apiKeys.menu.actionsFor', { name: k.name })}
            alignEnd
            trigger={<Icon name="more" />}
            items={items(k)}
          />
        ),
    },
  ];

  return (
    <div className={styles.keys}>
      <DataTable
        caption={caption}
        columns={columns}
        rows={keys}
        getRowKey={(k) => k.id}
        getRowProps={(k) => ({
          ...menu.bind(k, { disabled: items(k).length === 0 }),
          tabIndex: 0,
          'data-status': keyStatus(k, now),
          ...(keyStatus(k, now) === 'revoked' ? { className: styles.revoked } : {}),
        })}
      />
      <ContextMenu menu={menu} label={t('apiKeys.menu.label')} items={items} />
    </div>
  );
}
