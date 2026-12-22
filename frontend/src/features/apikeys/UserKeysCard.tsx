import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { apiKeyQueryKeys, apiKeysApi, readKeyList, type ApiKey } from '../../api/apiKeys';
import type { User } from '../../api/types';
import { Button, Card, Skeleton, useToast } from '../../components';
import { t } from '../../i18n';
import styles from './ApiKeys.module.css';
import { keysErrorText } from './keyModel';
import { KeysTable } from './KeysTable';
import { RevokeKeyDialog } from './RevokeKeyDialog';

/** Team: the keys of one user, with revoke only (an admin never creates keys for others). */
export function UserKeysCard({ user }: { user: User }) {
  const client = useQueryClient();
  const toast = useToast();
  const [revoking, setRevoking] = useState<ApiKey | null>(null);
  const query = useQuery({
    queryKey: apiKeyQueryKeys.ofUser(user.id),
    queryFn: ({ signal }) => apiKeysApi.ofUser(user.id, { signal }).then(readKeyList),
    retry: false,
  });

  return (
    <Card title={t('apiKeys.team.title')}>
      {query.isLoading ? <Skeleton /> : null}
      {query.isError ? (
        <div role="alert" className="stack">
          <p>{keysErrorText(query.error)}</p>
          <div className={styles.row}>
            <Button size="sm" onClick={() => void query.refetch()}>
              {t('common.retry')}
            </Button>
          </div>
        </div>
      ) : null}
      {query.data ? (
        query.data.items.length === 0 ? (
          <p className={styles.muted}>{t('apiKeys.team.empty')}</p>
        ) : (
          <KeysTable
            keys={query.data.items}
            caption={t('apiKeys.team.caption', { name: user.display_name })}
            onRevoke={setRevoking}
          />
        )
      ) : null}
      {revoking ? (
        <RevokeKeyDialog
          keyItem={revoking}
          ownerName={user.display_name}
          onClose={() => setRevoking(null)}
          onRevoke={async () => {
            await apiKeysApi.revokeOfUser(user.id, revoking.id);
            await client.invalidateQueries({ queryKey: apiKeyQueryKeys.ofUser(user.id) });
            toast.show(t('apiKeys.revoke.done'));
          }}
        />
      ) : null}
    </Card>
  );
}
