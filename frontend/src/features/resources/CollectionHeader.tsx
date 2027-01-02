import {
  Badge,
  Button,
  ContextMenu,
  Icon,
  StatusLabel,
  cx,
  useContextMenu,
} from '../../components';
import { t } from '../../i18n';
import type { Collection } from '../../api/types';
import styles from './Explorer.module.css';
import { useProviderNames } from './hooks';
import { useCollectionActions } from './useCollectionActions';

/** Name, description and allowed providers of the selected collection, with manager actions. */
export function CollectionHeader({ collection }: { collection: Collection }) {
  const { name: providerName } = useProviderNames();
  const actions = useCollectionActions();
  const menu = useContextMenu<Collection>();
  const archived = collection.archived_at !== null;

  return (
    <>
      <section
        className={styles.collectionHeader}
        aria-labelledby="collection-title"
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={actions.canManage ? 0 : undefined}
        {...menu.bind(collection)}
      >
        <p className={cx('label', styles.strip)}>{t('resources.filters.collection')}</p>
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
            <Badge tone="muted" mono>
              {t('resources.collections.noProviders')}
            </Badge>
          ) : (
            collection.allowed_providers.map((id) => (
              <Badge key={id} mono>
                {providerName(id)}
              </Badge>
            ))
          )}
        </p>
        {archived ? (
          <p className={styles.muted}>{t('resources.collections.archivedNote')}</p>
        ) : null}
        {actions.canManage ? (
          <div className={styles.actions}>
            <Button size="sm" onClick={() => actions.edit(collection)}>
              <Icon name="edit" size={16} />
              {t('resources.collections.edit')}
            </Button>
            <Button
              size="sm"
              loading={actions.archiving}
              onClick={() => actions.toggleArchive(collection)}
            >
              {t(archived ? 'resources.collections.unarchive' : 'resources.collections.archive')}
            </Button>
            <Button size="sm" variant="danger" onClick={() => actions.remove(collection)}>
              {t('resources.collections.delete')}
            </Button>
          </div>
        ) : null}
      </section>
      <ContextMenu menu={menu} label={t('resources.menu.collection')} items={actions.menuItems} />
      {actions.dialogs}
    </>
  );
}
