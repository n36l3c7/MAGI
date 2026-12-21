import styles from './Logo.module.css';
import { cx } from './cx';

interface LogoProps {
  size?: 'sm' | 'md' | 'lg';
  /** The letter M alone, in the same serif: for a container too narrow for the wordmark. */
  compact?: boolean;
  className?: string;
}

/** MAGI wordmark in heavy serif. Plain text, so it scales and reads with any tool. */
export function Logo({ size = 'sm', compact, className }: LogoProps) {
  return (
    <span className={cx(styles.logo, styles[size], compact && styles.compact, className)}>
      {compact ? (
        <>
          <span aria-hidden="true">M</span>
          <span className="sr-only">MAGI</span>
        </>
      ) : (
        'MAGI'
      )}
    </span>
  );
}
