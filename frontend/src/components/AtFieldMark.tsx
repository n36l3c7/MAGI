import type { ReactNode } from 'react';
import { t } from '../i18n';
import { AtFieldEmblem, type AtFieldState } from './AtFieldEmblem';
import styles from './AtFieldMark.module.css';
import { cx } from './cx';

interface AtFieldMarkProps {
  className?: string;
  /** What was excluded, for example a collection name: shown next to the caption. */
  children?: ReactNode;
  rings?: number;
  size?: 16 | 24 | 48 | 96;
  state?: AtFieldState;
}

/** The AT Field emblem with its mono caption, shown where something was excluded. */
export function AtFieldMark({ className, children, rings, size = 16, state }: AtFieldMarkProps) {
  return (
    <span className={cx(styles.wrap, state === 'blocked' && styles.blocked, className)}>
      <AtFieldEmblem size={size} {...(rings ? { rings } : {})} {...(state ? { state } : {})} />
      <span className={styles.mark} title={t('atField.description')}>
        {t('atField.mark')}
      </span>
      {children ? <> {children}</> : null}
    </span>
  );
}
