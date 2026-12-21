import { Link } from 'react-router-dom';
import { cx } from './cx';
import styles from './ModulePlate.module.css';
import { statusText, type StatusLevel } from './status';

interface ModulePlateProps {
  /** Module name, for example "Melchior". */
  label: string;
  status: StatusLevel;
  /** Destination (the Stato page). */
  to: string;
  /** Hidden state word and name only for assistive technology (collapsed sidebar). */
  compact?: boolean;
  /** Extra attribute for tests and styling hooks. */
  moduleId?: string;
  className?: string;
  onClick?: () => void;
}

/** Chamfered status plate: module name and written state, colour from the state. A link. */
export function ModulePlate({
  label,
  status,
  to,
  compact,
  moduleId,
  className,
  onClick,
}: ModulePlateProps) {
  return (
    <Link
      to={to}
      data-module={moduleId}
      onClick={onClick}
      className={cx(styles.plate, styles[status], compact && styles.compact, className)}
    >
      <span className={compact ? 'sr-only' : undefined}>{label}</span>{' '}
      <span className={compact ? 'sr-only' : styles.state}>{statusText(status)}</span>
    </Link>
  );
}
