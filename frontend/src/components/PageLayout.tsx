import type { ReactNode } from 'react';
import { t } from '../i18n';
import { cx } from './cx';
import styles from './PageLayout.module.css';

interface PageLayoutProps {
  /** `narrow` 640 px (forms), `default` 1000 px (lists, documents), `wide` 1280 px. */
  width?: 'narrow' | 'default' | 'wide';
  /** Bar pinned at the top: breadcrumb, title of a session, page-level actions. */
  topBar?: ReactNode;
  children: ReactNode;
  className?: string;
}

/** The one page frame: optional top bar, then a centred column with the standard paddings. */
export function PageLayout({ width = 'default', topBar, children, className }: PageLayoutProps) {
  return (
    <div className={styles.layout}>
      {topBar ? (
        <div className={styles.top} role="toolbar" aria-label={t('shell.layout.topBar')}>
          {topBar}
        </div>
      ) : null}
      <div className={styles.page}>
        <div className={cx(styles.inner, styles[width], className)}>{children}</div>
      </div>
    </div>
  );
}
