import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { queryKeys } from '../../api/keys';
import { PERMISSIONS } from '../../api/types';
import { Badge, Button, Icon, StatusLabel, useToast } from '../../components';
import { t } from '../../i18n';
import { collectionsApi } from '../../api/resources';
import type { Collection } from '../../api/types';
import { CollectionDialog } from './CollectionDialog';
import { ConfirmDialog } from './ConfirmDialog';
import styles from './Explorer.module.css';
import { useProviderNames } from './hooks';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';

/** Name, description and allowed providers of the selected collection, with manager actions. */
export function CollectionHeader({ collection }: { collection: Collection }) {
  const { has } = usePermissions();
  const toast = useToast();
  const client = useQueryClient();
  const navigate = useNavigate();
  const { name: providerName } = useProviderNames();
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const canManage = has(PERMISSIONS.collectionsManage);
  const archived = collection.archived_at !== null;

  const refresh = () => client.invalidateQueries({ queryKey: queryKeys.collections });

  const archive = useMutation({
    mutationFn: () => collectionsApi.update(collection.id, { archived: !archived }),
    onSuccess: async () => {
      await refresh();
      toast.show(
        t(archived ? 'resources.collections.unarchived' : 'resources.collections.archivedDone'),
      );
    },
    onError: (error) => toast.show(resourceErrorMessage(error)),
  });

  return (
    <section className={styles.collectionHeader} aria-labelledby="collection-title">
      <div className={styles.collectionTitleRow}>
        <h2 id="collection-title" className={styles.collectionTitle}>
          {collection.name}
        </h2>
        {archived ? (
          <StatusLabel status="degraded" text={t('resources.collections.archivedLabel')} />
        ) : null}
      </div>
      {collection.description ? <p className={styles.muted}>{collection.description}</p> : null}
      <p className={styles.tagRow}>
        <span className={styles.muted}>{t('resources.collections.providersShort')}</span>
        {collection.allowed_providers.length === 0 ? (
          <Badge tone="muted">{t('resources.collections.noProviders')}</Badge>
        ) : (
          collection.allowed_providers.map((id) => (
            <Badge key={id} tone="muted">
              {providerName(id)}
            </Badge>
          ))
        )}
      </p>
      {archived ? <p className={styles.muted}>{t('resources.collections.archivedNote')}</p> : null}
      {canManage ? (
        <div className={styles.actions}>
          <Button onClick={() => setEditing(true)}>
            <Icon name="edit" size={16} />
            {t('resources.collections.edit')}
          </Button>
          <Button loading={archive.isPending} onClick={() => archive.mutate()}>
            {t(archived ? 'resources.collections.unarchive' : 'resources.collections.archive')}
          </Button>
          <Button variant="danger" onClick={() => setDeleting(true)}>
            {t('resources.collections.delete')}
          </Button>
        </div>
      ) : null}
      {editing ? (
        <CollectionDialog collection={collection} onClose={() => setEditing(false)} />
      ) : null}
      {deleting ? (
        <ConfirmDialog
          title={t('resources.collections.deleteTitle', { name: collection.name })}
          confirmLabel={t('resources.collections.delete')}
          danger
          onClose={() => setDeleting(false)}
          onConfirm={async () => {
            await collectionsApi.remove(collection.id);
            await refresh();
            toast.show(t('resources.collections.deleted'));
            void navigate(resourcePaths.root);
          }}
        >
          <p>{t('resources.collections.deleteBody')}</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
