import { useEffect, useRef, type ReactNode } from 'react';
import styles from './PageHeader.module.css';

interface PageHeaderProps {
  title: string;
  actions?: ReactNode;
}

/** Page title in heavy serif (h1). Receives focus on mount so route changes are announced. */
export function PageHeader({ title, actions }: PageHeaderProps) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    ref.current?.focus({ preventScroll: true });
    document.title = `${title} · MAGI`;
  }, [title]);
  return (
    <header className={styles.header}>
      <h1 ref={ref} tabIndex={-1} className={styles.title}>
        {title}
      </h1>
      {actions ? <div className={styles.actions}>{actions}</div> : null}
    </header>
  );
}

interface PanelProps {
  title?: string;
  children: ReactNode;
  /** Heading level of the title (default h2). */
  headingLevel?: 2 | 3;
}

/** A surface that groups related content. */
export function Panel({ title, children, headingLevel = 2 }: PanelProps) {
  const Heading = headingLevel === 2 ? 'h2' : 'h3';
  return (
    <section className={styles.panel}>
      {title ? <Heading className={styles.panelTitle}>{title}</Heading> : null}
      {children}
    </section>
  );
}
