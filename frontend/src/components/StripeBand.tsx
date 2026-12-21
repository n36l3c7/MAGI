import type { ReactNode } from 'react';
import styles from './StripeBand.module.css';

/** Diagonal stripes: reserved for critical warnings. The text sits on a plain surface. */
export function StripeBand({ children }: { children: ReactNode }) {
  return (
    <div role="alert" className={styles.band}>
      <span className={styles.stripes} aria-hidden="true" />
      <div className={styles.content}>{children}</div>
    </div>
  );
}
