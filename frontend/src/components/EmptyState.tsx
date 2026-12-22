import type { ReactNode } from 'react';
import styles from './EmptyState.module.css';

interface EmptyStateProps {
  /** Left out when the page header above already says it. */
  title?: string;
  /** Explains what will appear here, or what to do next. */
  children?: ReactNode;
  action?: ReactNode;
  /** Heading level of the title. Default 2. */
  headingLevel?: 2 | 3;
  /** One mono line with the real cause or status code, e.g. `HTTP 404`. */
  code?: string | undefined;
}

/** Empty state on pure black with a large serif title. */
export function EmptyState({ title, children, action, headingLevel = 2, code }: EmptyStateProps) {
  const Heading = headingLevel === 2 ? 'h2' : 'h3';
  return (
    <section className={styles.empty}>
      {code ? <p className={styles.code}>{code}</p> : null}
      {title ? <Heading className={styles.title}>{title}</Heading> : null}
      {children ? <p className={styles.body}>{children}</p> : null}
      {action}
    </section>
  );
}
