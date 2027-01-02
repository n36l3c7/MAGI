import { useState } from 'react';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { usePermissions } from '../../api/auth';
import { PERMISSIONS, type Collection } from '../../api/types';
import { Button, ContextMenu, Icon, Skeleton, cx, useContextMenu } from '../../components';
import { formatNumber } from '../../lib/format';
import { t } from '../../i18n';
import { SidebarSlot } from '../shell';
import { CollectionDialog } from './CollectionDialog';
import styles from './CollectionsSlot.module.css';
import { useCollections } from './hooks';
import { resourceErrorMessage } from './messages';
import { resourcePaths } from './paths';
import { useCollectionActions } from './useCollectionActions';
import { ReviewEntries } from './ReviewEntries';

function CollectionLink({
  collection,
  active,
  menu,
}: {
  collection: Collection;
  active: boolean;
  menu: ReturnType<typeof useContextMenu<Collection>>;
}) {
  return (
    <li>
      <Link
        to={resourcePaths.collection(collection.id)}
        className={cx(styles.link, active && styles.active)}
        aria-current={active ? 'page' : undefined}
        {...menu.bind(collection)}
      >
        <span className={styles.name}>{collection.name}</span>
        <span
          className={styles.count}
          aria-label={t('resources.collections.count', { count: collection.document_count })}
        >
          {formatNumber(collection.document_count)}
        </span>
      </Link>
    </li>
  );
}

/**
 * The collections, in the sidebar slot: all documents, one row per collection with its count,
 * the trash and, for those who may, "new collection". Right click: open, edit, archive, delete.
 */
export function CollectionsSlot() {
  const { has } = usePermissions();
  const location = useLocation();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const collections = useCollections();
  const actions = useCollectionActions();
  const menu = useContextMenu<Collection>();
  const [creating, setCreating] = useState(false);
  const [showArchived, setShowArchived] = useState(false);

  const onExplorer = location.pathname === resourcePaths.root;
  const inTrash = location.pathname === resourcePaths.trash;
  const selected = onExplorer ? params.get('c') : null;
  // A review list has its own entry: "all documents" is not the current page there.
  const onAll = onExplorer && !selected && !params.get('review');
  const list = collections.data ?? [];
  const active = list.filter((c) => c.archived_at === null);
  const archived = list.filter((c) => c.archived_at !== null);
  const total = list.reduce((sum, c) => sum + c.document_count, 0);

  return (
    <SidebarSlot label={t('resources.collections.title')}>
      <nav aria-label={t('resources.collections.title')}>
        <ul className={styles.list}>
          <li>
            <Link
              to={resourcePaths.root}
              className={cx(styles.link, onAll && styles.active)}
              aria-current={onAll ? 'page' : undefined}
            >
              <span className={styles.name}>{t('resources.collections.all')}</span>
              {collections.data ? (
                <span className={styles.count}>{formatNumber(total)}</span>
              ) : null}
            </Link>
          </li>
          {collections.isLoading ? (
            <li aria-hidden="true">
              <Skeleton className={styles.skeleton} />
            </li>
          ) : null}
          {active.map((c) => (
            <CollectionLink key={c.id} collection={c} active={selected === c.id} menu={menu} />
          ))}
        </ul>

        {collections.isError ? (
          <div role="alert" className={styles.error}>
            <p>{resourceErrorMessage(collections.error)}</p>
            <Button size="sm" onClick={() => void collections.refetch()}>
              {t('common.retry')}
            </Button>
          </div>
        ) : null}

        {archived.length > 0 ? (
          <div>
            <button
              type="button"
              className={styles.toggle}
              aria-expanded={showArchived}
              aria-controls="archived-collections"
              onClick={() => setShowArchived((v) => !v)}
            >
              <Icon name={showArchived ? 'chevron-down' : 'chevron-right'} size={14} />
              {t('resources.collections.archivedGroup', { count: archived.length })}
            </button>
            {showArchived ? (
              <ul id="archived-collections" className={styles.list}>
                {archived.map((c) => (
                  <CollectionLink
                    key={c.id}
                    collection={c}
                    active={selected === c.id}
                    menu={menu}
                  />
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}

        <ReviewEntries />

        <ul className={cx(styles.list, styles.trash)}>
          <li>
            <Link
              to={resourcePaths.trash}
              className={cx(styles.link, inTrash && styles.active)}
              aria-current={inTrash ? 'page' : undefined}
            >
              <span className={styles.name}>{t('resources.collections.trash')}</span>
            </Link>
          </li>
          <li>
            <Link
              to={resourcePaths.tlp}
              className={cx(styles.link, location.pathname === resourcePaths.tlp && styles.active)}
              aria-current={location.pathname === resourcePaths.tlp ? 'page' : undefined}
            >
              <span className={styles.name}>{t('governance.tlp.link')}</span>
            </Link>
          </li>
        </ul>
      </nav>

      {has(PERMISSIONS.collectionsManage) ? (
        <button type="button" className={styles.new} onClick={() => setCreating(true)}>
          <Icon name="plus" size={14} />
          {t('resources.collections.new')}
        </button>
      ) : null}
      {creating ? <CollectionDialog onClose={() => setCreating(false)} /> : null}
      <ContextMenu
        menu={menu}
        label={t('resources.menu.collection')}
        items={(c) => [
          {
            id: 'open',
            label: t('resources.menu.open'),
            onSelect: () => void navigate(resourcePaths.collection(c.id)),
          },
          ...actions.menuItems(c),
        ]}
      />
      {actions.dialogs}
    </SidebarSlot>
  );
}
