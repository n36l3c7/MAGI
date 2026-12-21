import type { ReactNode } from 'react';
import { t } from '../i18n';
import styles from './Badge.module.css';
import { cx } from './cx';
import { Icon } from './icons';

interface BadgeProps {
  children: ReactNode;
  tone?: 'outline' | 'solid' | 'muted';
  mono?: boolean;
  className?: string;
}

/** Neutral label. Never carries status colour: use StatusLabel for that. */
export function Badge({ children, tone = 'outline', mono, className }: BadgeProps) {
  return (
    <span
      className={cx(
        styles.badge,
        tone === 'solid' && styles.solid,
        tone === 'muted' && styles.muted,
        mono && styles.mono,
        className,
      )}
    >
      {children}
    </span>
  );
}

interface TagProps {
  children: string;
  onRemove?: () => void;
}

/** A tag, optionally removable (the remove button has its own accessible name). */
export function Tag({ children, onRemove }: TagProps) {
  return (
    <span className={cx(styles.badge, styles.mono)}>
      {children}
      {onRemove ? (
        <button
          type="button"
          className={styles.remove}
          aria-label={t('common.removeTag', { tag: children })}
          onClick={onRemove}
        >
          <Icon name="close" size={14} />
        </button>
      ) : null}
    </span>
  );
}

const TLP_LABEL: Record<string, string> = {
  clear: 'TLP:CLEAR',
  green: 'TLP:GREEN',
  amber: 'TLP:AMBER',
  amber_strict: 'TLP:AMBER+STRICT',
  red: 'TLP:RED',
};

/** TLP marking as text, monochrome like the rest of the interface. */
export function TlpBadge({ tlp }: { tlp: string }) {
  return (
    <Badge
      mono
      className={styles.tlp}
      tone={tlp === 'red' || tlp === 'amber_strict' ? 'solid' : 'outline'}
    >
      {TLP_LABEL[tlp] ?? `TLP:${tlp.toUpperCase()}`}
    </Badge>
  );
}
