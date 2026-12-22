import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { apiKeyQueryKeys, apiKeysApi, type ApiKey } from '../../api/apiKeys';
import { useMe } from '../../api/auth';
import { PERMISSIONS } from '../../api/types';
import {
  Button,
  Card,
  EmptyState,
  Icon,
  PageHeader,
  PageLayout,
  RouteProgress,
  useToast,
} from '../../components';
import { t } from '../../i18n';
import { copyText } from '../governance/errors';
import styles from './ApiKeys.module.css';
import { CreateKeyDialog } from './CreateKeyDialog';
import { allowedScopes, keysErrorText, keyStatus } from './keyModel';
import { KeysTable } from './KeysTable';
import { RevokeKeyDialog } from './RevokeKeyDialog';

/** `/profilo/chiavi`: the signed-in user's own API keys. */
export function ApiKeysPage() {
  const me = useMe();
  const client = useQueryClient();
  const toast = useToast();
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<ApiKey | null>(null);

  const query = useQuery({
    queryKey: apiKeyQueryKeys.own,
    queryFn: ({ signal }) => apiKeysApi.list({ signal }),
    retry: false,
  });

  const refresh = () => client.invalidateQueries({ queryKey: apiKeyQueryKeys.own });
  const data = query.data;
  // Without it the keys can still be listed and revoked, not created.
  const canCreate = me?.permissions.includes(PERMISSIONS.apiKeysUse) ?? false;
  const active = (data?.items ?? []).filter((k) => keyStatus(k) === 'active').length;
  const full = data !== undefined && active >= data.max_keys;
  const example = `curl -H "Authorization: Bearer <chiave>" ${window.location.origin}/api/v1/sessions`;

  const copyExample = async () => {
    const ok = await copyText(example);
    toast.show(t(ok ? 'apiKeys.howTo.copied' : 'apiKeys.howTo.copyFailed'));
  };

  return (
    <PageLayout width="wide">
      <PageHeader
        title={t('apiKeys.title')}
        description={t('apiKeys.description')}
        actions={
          data && canCreate ? (
            <Button variant="primary" disabled={full} onClick={() => setCreating(true)}>
              <Icon name="plus" size={16} />
              {t('apiKeys.new')}
            </Button>
          ) : null
        }
      />
      <div className={styles.stack}>
        <p>{t('apiKeys.intro')}</p>
        <p className={styles.warning}>{t('apiKeys.passwordNote')}</p>
        {canCreate ? null : <p className={styles.muted}>{t('apiKeys.noPermission')}</p>}

        {query.isLoading ? <RouteProgress section={t('apiKeys.title')} /> : null}
        {query.isError ? (
          <div role="alert" className="stack">
            <p>{keysErrorText(query.error)}</p>
            <div className={styles.row}>
              <Button onClick={() => void query.refetch()}>{t('common.retry')}</Button>
            </div>
          </div>
        ) : null}

        {data ? (
          <>
            <p className={styles.count}>
              {active === 1
                ? t('apiKeys.countOne', { max: data.max_keys })
                : t('apiKeys.count', { active, max: data.max_keys })}
              {full ? ` ${t('apiKeys.limitReached')}` : ''}
            </p>
            {data.items.length === 0 ? (
              <EmptyState title={t('apiKeys.empty.title')}>
                {t(canCreate ? 'apiKeys.empty.body' : 'apiKeys.empty.bodyReadOnly')}
              </EmptyState>
            ) : (
              <KeysTable
                keys={data.items}
                caption={t('apiKeys.tableCaption')}
                onRevoke={setRevoking}
              />
            )}
          </>
        ) : null}

        <Card title={t('apiKeys.howTo.title')}>
          <div className="stack">
            <p>{t('apiKeys.howTo.body')}</p>
            <div
              className={styles.code}
              role="group"
              aria-label={t('apiKeys.howTo.exampleLabel')}
              data-testid="api-key-example"
            >
              {example}
            </div>
            <div className={styles.row}>
              <Button size="sm" onClick={() => void copyExample()}>
                {t('apiKeys.howTo.copy')}
              </Button>
            </div>
          </div>
        </Card>
      </div>

      {creating && data && canCreate ? (
        <CreateKeyDialog
          maxDays={data.max_days}
          mfaRequired={data.mfa_required}
          passwordRequired={data.password_required}
          scopeChoices={allowedScopes(me?.permissions ?? [], data.forbidden_scopes)}
          onCreated={() => void refresh()}
          onClose={() => setCreating(false)}
        />
      ) : null}

      {revoking ? (
        <RevokeKeyDialog
          keyItem={revoking}
          onClose={() => setRevoking(null)}
          onRevoke={async () => {
            await apiKeysApi.revoke(revoking.id);
            await refresh();
            toast.show(t('apiKeys.revoke.done'));
          }}
        />
      ) : null}
    </PageLayout>
  );
}
