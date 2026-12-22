import type { ReactNode } from 'react';
import { t } from '../../i18n';
import styles from './AuthLayout.module.css';

interface AuthLayoutProps {
  title: string;
  subtitle?: string;
  children?: ReactNode;
  /** Read-out lines under the brand, in mono. */
  readout?: ReactNode;
  /** A wider right column, for pages with a QR code and a list of codes. */
  wide?: boolean;
}

/**
 * Full black sign-in layout: the brand block with its double rule on the left, the form on
 * the right. Under 900 px the two stack. Controls are 44 px tall here.
 */
export function AuthLayout({ title, subtitle, children, readout, wide }: AuthLayoutProps) {
  return (
    <main className={styles.page} id="main">
      <div className={styles.brand}>
        <div className={styles.rule} aria-hidden="true" />
        <p className={styles.big}>MAGI</p>
        <div className={styles.rule} aria-hidden="true" />
        <p className={styles.tagline}>{t('auth.login.subtitle')}</p>
        {readout ? <div className={styles.readout}>{readout}</div> : null}
      </div>
      <div className={styles.side}>
        <div className={wide ? styles.formWide : styles.form}>
          <header className={styles.head}>
            <h1 className={styles.title}>{title}</h1>
            {subtitle ? <p className={styles.subtitle}>{subtitle}</p> : null}
          </header>
          {children}
        </div>
      </div>
    </main>
  );
}
