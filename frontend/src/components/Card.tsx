import type { HTMLAttributes, ReactNode } from 'react';
import styles from './Card.module.css';
import { cx } from './cx';

interface CardProps extends Omit<HTMLAttributes<HTMLElement>, 'title'> {
  title?: ReactNode;
  /** Right side of the heading: a status, a count, a menu. */
  actions?: ReactNode;
  /** Bottom row, pinned to the bottom of the card (equal cards in a grid). */
  footer?: ReactNode;
  /** Heading level of the title (default 3: pages own the h1 and h2). */
  headingLevel?: 2 | 3 | 4;
  /**
   * `plain` for tables and forms, `framed` (default) for cards with the header strip,
   * `signal` for status, verdicts and alerts.
   */
  level?: 'plain' | 'framed' | 'signal';
  /** Real position in the page, shown as `01 ──` before the title (decorative). */
  index?: number;
  /** Id of the title: the section is then named by it (`aria-labelledby`). */
  headingId?: string;
  /** An orange rule along the top edge, without the rest of the `signal` look. */
  stripe?: boolean;
}

/** Surface with an optional header strip and footer. */
export function Card({
  title,
  actions,
  footer,
  headingLevel = 3,
  level = 'framed',
  index,
  headingId,
  stripe = false,
  className,
  children,
  ...rest
}: CardProps) {
  const Heading = `h${headingLevel}` as 'h2' | 'h3' | 'h4';
  return (
    <section
      className={cx(styles.card, styles[level], stripe && styles.stripe, className)}
      data-level={level}
      aria-labelledby={title ? headingId : undefined}
      {...rest}
    >
      {title || actions ? (
        <div className={styles.head}>
          {index !== undefined ? (
            <span className={styles.index} aria-hidden="true">
              {String(index).padStart(2, '0')} ──
            </span>
          ) : null}
          {title ? (
            <Heading id={headingId} className={styles.title}>
              {title}
            </Heading>
          ) : (
            <span />
          )}
          {actions ? <div className={styles.actions}>{actions}</div> : null}
        </div>
      ) : null}
      {children}
      {footer ? <div className={styles.footer}>{footer}</div> : null}
    </section>
  );
}
