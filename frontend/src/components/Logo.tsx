import styles from './Logo.module.css';
import { cx } from './cx';

interface LogoProps {
  size?: 'sm' | 'md' | 'lg';
  className?: string;
}

/** MAGI wordmark in heavy serif. Plain text, so it scales and reads with any tool. */
export function Logo({ size = 'sm', className }: LogoProps) {
  return <span className={cx(styles.logo, styles[size], className)}>MAGI</span>;
}
