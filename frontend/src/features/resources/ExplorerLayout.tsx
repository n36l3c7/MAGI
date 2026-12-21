import { Outlet } from 'react-router-dom';
import { PageLayout } from '../../components';
import styles from './Explorer.module.css';

/** The page frame of the explorer and the trash. The collections live in the sidebar slot. */
export function ExplorerLayout() {
  return (
    <PageLayout width="wide">
      <div className={styles.main}>
        <Outlet />
      </div>
    </PageLayout>
  );
}
