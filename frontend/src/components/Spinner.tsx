import { t } from '../i18n';
import { cx } from './cx';
import styles from './Spinner.module.css';

// A pointy-top hexagon with sides of 9 units (perimeter 54).
const HEX = 'M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z';

interface SpinnerProps {
  size?: number;
  /** Text for assistive technology. */
  label?: string;
  /** Hide from assistive technology (the parent already announces the busy state). */
  decorative?: boolean;
  className?: string;
}

export function Spinner({
  size = 24,
  label = t('common.loading'),
  decorative,
  className,
}: SpinnerProps) {
  return (
    <span
      className={cx(styles.wrap, className)}
      role={decorative ? undefined : 'status'}
      aria-hidden={decorative || undefined}
    >
      <svg width={size} height={size} viewBox="0 0 24 24" focusable="false">
        <path className={styles.track} d={HEX} fill="none" strokeWidth="2" />
        <path className={styles.arc} d={HEX} fill="none" strokeWidth="3" />
      </svg>
      {decorative ? null : <span className="sr-only">{label}</span>}
    </span>
  );
}

/** Placeholder block; size it from the parent's CSS. */
export function Skeleton({ className }: { className?: string }) {
  return <span className={cx(styles.skeleton, className)} aria-hidden="true" />;
}
