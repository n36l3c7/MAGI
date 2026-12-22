import type { ReactNode } from 'react';
import styles from './FullBleedPage.module.css';
import { cx } from './cx';
import { Logo } from './Logo';

interface FullBleedPageProps {
  title: string;
  subtitle?: string;
  /** One mono line with the real cause or status code. */
  code?: string | undefined;
  children?: ReactNode;
  /** Show the MAGI wordmark above the title. */
  logo?: boolean;
  wide?: boolean;
}

/** Pure black page with a large serif title: sign-in screens and empty states. */
export function FullBleedPage({
  title,
  subtitle,
  code,
  children,
  logo = true,
  wide,
}: FullBleedPageProps) {
  return (
    <main className={styles.page} id="main">
      <header className={styles.head}>
        {logo ? <Logo size="md" /> : null}
        {code ? <p className={styles.code}>{code}</p> : null}
        <h1 className={styles.title}>{title}</h1>
        {subtitle ? <p className={styles.subtitle}>{subtitle}</p> : null}
      </header>
      {children ? <div className={cx(styles.body, wide && styles.wideBody)}>{children}</div> : null}
    </main>
  );
}
