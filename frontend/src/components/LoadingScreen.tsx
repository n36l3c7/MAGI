import { t } from '../i18n';
import { Spinner } from './Spinner';
import styles from './FullBleedPage.module.css';

/** Full-screen wait on a black background (initial session check, lazy routes). */
export function LoadingScreen({ label = t('app.loading') }: { label?: string }) {
  return (
    <main className={styles.page} id="main" aria-busy="true">
      <Spinner size={32} label={label} />
    </main>
  );
}
