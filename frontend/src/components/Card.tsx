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
}

/** Surface with an optional heading and footer. */
export function Card({
  title,
  actions,
  footer,
  headingLevel = 3,
  className,
  children,
  ...rest
}: CardProps) {
  const Heading = `h${headingLevel}` as 'h2' | 'h3' | 'h4';
  return (
    <section className={cx(styles.card, className)} {...rest}>
      {title || actions ? (
        <div className={styles.head}>
          {title ? <Heading className={styles.title}>{title}</Heading> : <span />}
          {actions ? <div className={styles.actions}>{actions}</div> : null}
        </div>
      ) : null}
      {children}
      {footer ? <div className={styles.footer}>{footer}</div> : null}
    </section>
  );
}
