import { Link } from 'react-router-dom';
import type { Collection, Folder, Uuid } from '../../../api/types';
import { t } from '../../../i18n';
import { resourcePaths } from '../paths';
import { dropProps } from './dnd';
import { pathTo } from './folderModel';
import styles from './Folders.module.css';
import type { FolderActions } from './useFolderActions';

export function Breadcrumbs({
  collection,
  folders,
  openId,
  actions,
}: {
  collection: Collection;
  folders: readonly Folder[];
  openId: Uuid | null;
  actions: FolderActions;
}) {
  const crumbs = [
    { id: null as Uuid | null, name: collection.name },
    ...pathTo(folders, openId).map((f) => ({ id: f.id as Uuid | null, name: f.name })),
  ];
  return (
    <nav aria-label={t('resources.folders.path')}>
      <ol className={styles.crumbs}>
        {crumbs.map((crumb) => (
          <li key={crumb.id ?? 'top'}>
            <Link
              to={resourcePaths.folder(collection.id, crumb.id)}
              className={styles.crumb}
              aria-current={crumb.id === openId ? 'page' : undefined}
              {...actions.bind({ id: crumb.id }, 'tree')}
              {...dropProps(crumb.id, actions.drop)}
            >
              {crumb.name}
            </Link>
          </li>
        ))}
      </ol>
    </nav>
  );
}
