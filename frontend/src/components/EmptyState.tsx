import type { ReactNode } from 'react';
import styles from './EmptyState.module.css';

interface EmptyStateProps {
  title: string;
  /** Explains what will appear here, or what to do next. */
  children?: ReactNode;
  action?: ReactNode;
  /** Heading level of the title. Default 2. */
  headingLevel?: 2 | 3;
}

/** Empty state on pure black with a large serif title. */
export function EmptyState({ title, children, action, headingLevel = 2 }: EmptyStateProps) {
  const Heading = headingLevel === 2 ? 'h2' : 'h3';
  return (
    <section className={styles.empty}>
      <Heading className={styles.title}>{title}</Heading>
      {children ? <p className={styles.body}>{children}</p> : null}
      {action}
    </section>
  );
}
