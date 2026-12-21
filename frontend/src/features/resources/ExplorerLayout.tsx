import { Outlet } from 'react-router-dom';
import { CollectionsPanel } from './CollectionsPanel';
import styles from './Explorer.module.css';

/** Two columns: the collections and, beside them, the routed page (documents or trash). */
export function ExplorerLayout() {
  return (
    <div className={styles.layout}>
      <CollectionsPanel />
      <div className={styles.main}>
        <Outlet />
      </div>
    </div>
  );
}
