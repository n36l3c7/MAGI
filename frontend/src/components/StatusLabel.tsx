import styles from './StatusLabel.module.css';
import { statusText, type StatusLevel } from './status';
import { cx } from './cx';

interface StatusLabelProps {
  status: StatusLevel;
  /** Replaces the default word (for example "Operativo"). */
  text?: string;
  className?: string;
}

/** The only place where status colour appears with plain text: colour + shape + words. */
export function StatusLabel({ status, text, className }: StatusLabelProps) {
  return (
    <span className={cx(styles.label, styles[status], className)}>
      <span className={styles.dot} aria-hidden="true" />
      <span>{text ?? statusText(status)}</span>
    </span>
  );
}
