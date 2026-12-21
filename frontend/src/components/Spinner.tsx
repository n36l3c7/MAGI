import { t } from '../i18n';
import { cx } from './cx';
import styles from './Spinner.module.css';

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
      <svg
        className={styles.spinner}
        width={size}
        height={size}
        viewBox="0 0 24 24"
        focusable="false"
      >
        <circle className={styles.track} cx="12" cy="12" r="9" fill="none" strokeWidth="3" />
        <path
          className={styles.arc}
          d="M12 3a9 9 0 0 1 9 9"
          fill="none"
          strokeWidth="3"
          strokeLinecap="round"
        />
      </svg>
      {decorative ? null : <span className="sr-only">{label}</span>}
    </span>
  );
}

/** Placeholder block; size it from the parent's CSS. */
export function Skeleton({ className }: { className?: string }) {
  return <span className={cx(styles.skeleton, className)} aria-hidden="true" />;
}
