import { t } from '../i18n';
import styles from './RouteProgress.module.css';
import { Skeleton } from './Spinner';

/** A section being loaded: segmented bar, mono caption and hatched skeletons. */
export function RouteProgress({ section }: { section?: string | undefined }) {
  return (
    <div className={styles.wrap} aria-busy="true">
      <div className={styles.bar} aria-hidden="true" />
      <p className={styles.caption} role="status">
        {section ? t('app.loadingSection', { section }) : t('app.loading')}
      </p>
      <div className={styles.body} aria-hidden="true">
        <Skeleton className={styles.title} />
        <Skeleton className={styles.block} />
        <Skeleton className={styles.block} />
      </div>
    </div>
  );
}
