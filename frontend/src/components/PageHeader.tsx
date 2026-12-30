import { useEffect, useRef, type ReactNode } from 'react';
import { titleMayTakeFocus } from './pageFocus';
import styles from './PageHeader.module.css';

interface PageHeaderProps {
  title: string;
  /** One line under or beside the title: counts, what the page is for. */
  description?: ReactNode;
  actions?: ReactNode;
  /** The title is data (an IP, a hash): data font, long values wrap anywhere. */
  mono?: boolean;
}

/**
 * Page title in heavy orange serif (h1) over the double teal rule. Receives focus on mount
 * so route changes are announced.
 */
export function PageHeader({ title, description, actions, mono }: PageHeaderProps) {
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    // A page that finishes loading under an open dialog must not pull focus out of it.
    // Nor a page that appears after the person has started using what is on screen.
    if (titleMayTakeFocus() && !document.activeElement?.closest('[role="dialog"]')) {
      ref.current?.focus({ preventScroll: true });
    }
    document.title = `${title} · MAGI`;
  }, [title]);
  return (
    <header className={styles.wrap}>
      <div className={styles.header}>
        <div className={styles.titles}>
          <h1
            ref={ref}
            tabIndex={-1}
            className={mono ? `${styles.title} ${styles.mono}` : styles.title}
          >
            {title}
          </h1>
          {description ? <p className={styles.description}>{description}</p> : null}
        </div>
        {actions ? <div className={styles.actions}>{actions}</div> : null}
      </div>
      <div className={styles.rule} aria-hidden="true" />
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
