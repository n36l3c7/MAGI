import styles from './Avatar.module.css';
import { cx } from './cx';

/** Up to two initials from a display name: "Marco Rossi" gives "MR", "marco.r" gives "MR". */
export function initials(name: string): string {
  const words = name
    .trim()
    .split(/[\s._-]+/)
    .filter(Boolean);
  if (words.length === 0) return '?';
  const first = words[0]!;
  const last = words.length > 1 ? words[words.length - 1]! : '';
  return (first.charAt(0) + last.charAt(0)).toUpperCase();
}

interface AvatarProps {
  /** Full name: it is the accessible name, the initials are only the picture. */
  name: string;
  size?: 'sm' | 'md' | 'lg';
  /** Draws a ring in the background colour, for overlapping avatars. */
  stacked?: boolean;
  className?: string;
}

/** Round badge with initials. */
export function Avatar({ name, size = 'md', stacked, className }: AvatarProps) {
  return (
    <span
      role="img"
      aria-label={name}
      title={name}
      className={cx(
        styles.avatar,
        size === 'sm' && styles.sm,
        size === 'lg' && styles.lg,
        stacked && styles.stacked,
        className,
      )}
    >
      <span aria-hidden="true">{initials(name)}</span>
    </span>
  );
}
