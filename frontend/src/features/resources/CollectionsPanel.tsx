import { useState } from 'react';
import { Link, useLocation, useSearchParams } from 'react-router-dom';
import { PERMISSIONS } from '../../api/types';
import { usePermissions } from '../../api/auth';
import { Badge, Button, Icon, Skeleton, cx } from '../../components';
import { formatNumber } from '../../lib/format';
import { t } from '../../i18n';
import type { Collection } from '../../api/types';
import { CollectionDialog } from './CollectionDialog';
import styles from './Explorer.module.css';
import { useCollections, useProviderNames } from './hooks';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';

function CollectionLink({
  collection,
  active,
  providerName,
}: {
  collection: Collection;
  active: boolean;
  providerName: (id: string) => string;
}) {
  return (
    <li>
      <Link
        to={resourcePaths.collection(collection.id)}
        className={cx(styles.navLink, active && styles.navActive)}
        aria-current={active ? 'page' : undefined}
      >
        <span className={styles.navLine}>
          <span className={styles.navName}>{collection.name}</span>
          <span
            className={styles.count}
            aria-label={t('resources.collections.count', { count: collection.document_count })}
          >
            {formatNumber(collection.document_count)}
          </span>
        </span>
        <span className={styles.tagRow}>
          {collection.allowed_providers.length === 0 ? (
            <Badge tone="muted">{t('resources.collections.noProviders')}</Badge>
          ) : (
            collection.allowed_providers.map((id) => (
              <Badge key={id} tone="muted">
                {providerName(id)}
              </Badge>
            ))
          )}
        </span>
      </Link>
    </li>
  );
}

/** Left column of the explorer: collections, all documents and the trash. */
export function CollectionsPanel() {
  const { has } = usePermissions();
  const location = useLocation();
  const [params] = useSearchParams();
  const collections = useCollections();
  const { name: providerName } = useProviderNames();
  const [creating, setCreating] = useState(false);
  const [showArchived, setShowArchived] = useState(false);

  const inTrash = location.pathname === resourcePaths.trash;
  const selected = inTrash ? null : params.get('c');
  const list = collections.data ?? [];
  const active = list.filter((c) => c.archived_at === null);
  const archived = list.filter((c) => c.archived_at !== null);

  return (
    <aside className={styles.panel} aria-label={t('resources.collections.title')}>
      <nav aria-label={t('resources.collections.title')}>
        <ul className={styles.navList}>
          <li>
            <Link
              to={resourcePaths.root}
              className={cx(styles.navLink, !inTrash && !selected && styles.navActive)}
              aria-current={!inTrash && !selected ? 'page' : undefined}
            >
              <span className={styles.navName}>{t('resources.collections.all')}</span>
            </Link>
          </li>
          {collections.isLoading ? (
            <li aria-hidden="true">
              <Skeleton className={styles.navSkeleton} />
            </li>
          ) : null}
          {active.map((c) => (
            <CollectionLink
              key={c.id}
              collection={c}
              active={selected === c.id}
              providerName={providerName}
            />
          ))}
        </ul>

        {collections.isError ? (
          <div role="alert" className={styles.inlineError}>
            <p>{resourceErrorMessage(collections.error)}</p>
            <Button onClick={() => void collections.refetch()}>{t('common.retry')}</Button>
          </div>
        ) : null}

        {archived.length > 0 ? (
          <div className={styles.archived}>
            <button
              type="button"
              className={styles.groupToggle}
              aria-expanded={showArchived}
              aria-controls="archived-collections"
              onClick={() => setShowArchived((v) => !v)}
            >
              <Icon name={showArchived ? 'chevron-down' : 'chevron-right'} size={16} />
              {t('resources.collections.archivedGroup', { count: archived.length })}
            </button>
            {showArchived ? (
              <ul id="archived-collections" className={styles.navList}>
                {archived.map((c) => (
                  <CollectionLink
                    key={c.id}
                    collection={c}
                    active={selected === c.id}
                    providerName={providerName}
                  />
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}

        <ul className={cx(styles.navList, styles.trashList)}>
          <li>
            <Link
              to={resourcePaths.trash}
              className={cx(styles.navLink, inTrash && styles.navActive)}
              aria-current={inTrash ? 'page' : undefined}
            >
              <span className={styles.navName}>{t('resources.collections.trash')}</span>
            </Link>
          </li>
        </ul>
      </nav>

      {has(PERMISSIONS.collectionsManage) ? (
        <Button onClick={() => setCreating(true)}>
          <Icon name="plus" size={16} />
          {t('resources.collections.new')}
        </Button>
      ) : null}
      {creating ? <CollectionDialog onClose={() => setCreating(false)} /> : null}
    </aside>
  );
}
