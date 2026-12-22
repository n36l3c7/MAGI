import { t } from '../i18n';
import { Logo } from './Logo';
import styles from './LoadingScreen.module.css';

/** Full-screen wait on a black background (initial session check, lazy routes). */
export function LoadingScreen({ label = t('app.loading') }: { label?: string }) {
  return (
    <main className={styles.page} id="main" aria-busy="true">
      <Logo size="lg" />
      <span className={styles.bar} aria-hidden="true" />
      <p className={styles.caption} role="status">
        {label}
      </p>
    </main>
  );
}
