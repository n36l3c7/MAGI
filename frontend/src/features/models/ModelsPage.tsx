import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { providersApi } from '../../api/resources';
import { PERMISSIONS } from '../../api/types';
import { Button, EmptyState, PageHeader, PageLayout, Skeleton } from '../../components';
import { t } from '../../i18n';
import { useCollections } from '../resources/hooks';
import { ManageDrawer } from './ManageDrawer';
import { modelsErrorMessage } from './messages';
import styles from './Models.module.css';
import { ProviderCard } from './ProviderCard';

export function ModelsPage() {
  const { has } = usePermissions();
  const canManage = has(PERMISSIONS.providersManage);
  const [managing, setManaging] = useState<string | null>(null);

  const providers = useQuery({
    queryKey: queryKeys.providers,
    queryFn: ({ signal }) => providersApi.list({ signal }),
    retry: false,
  });
  const collections = useCollections();

  const list = providers.data ?? [];
  const selected = list.find((p) => p.id === managing) ?? null;

  return (
    <PageLayout width="wide">
      <PageHeader title={t('models.title')} description={t('models.intro')} />

      {providers.isLoading ? (
        <div aria-hidden="true">
          <Skeleton className={styles.skeleton} />
        </div>
      ) : null}

      {providers.isError ? (
        <div role="alert" className="stack">
          <p>{t('models.loadFailed')}</p>
          <p>{modelsErrorMessage(providers.error)}</p>
          <div className={styles.row}>
            <Button onClick={() => void providers.refetch()}>{t('common.retry')}</Button>
          </div>
        </div>
      ) : null}

      {providers.data && list.length === 0 ? (
        <EmptyState title={t('models.title')}>{t('models.empty')}</EmptyState>
      ) : null}

      <div className={styles.list} role="list" aria-label={t('models.listLabel')}>
        {list.map((provider) => (
          <div role="listitem" key={provider.id}>
            <ProviderCard
              provider={provider}
              collections={collections.data ?? null}
              canManage={canManage}
              onManage={() => setManaging(provider.id)}
            />
          </div>
        ))}
      </div>

      {selected && canManage ? (
        <ManageDrawer provider={selected} onClose={() => setManaging(null)} />
      ) : null}
    </PageLayout>
  );
}
