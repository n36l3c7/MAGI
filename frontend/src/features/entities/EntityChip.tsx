import { Link } from 'react-router-dom';
import { cx } from '../../components';
import styles from './EntityChip.module.css';
import { entityPaths } from './paths';
import { useEntityMenu } from './useEntityMenu';

interface EntityChipProps {
  type: string;
  value: string;
  className?: string;
}

/**
 * An indicator as text (never HTML): mono, dotted orange underline, a link to its page and a
 * context menu with copy, neutralised copy, search in documents and new session.
 */
export function EntityChip({ type, value, className }: EntityChipProps) {
  const menu = useEntityMenu();
  return (
    <>
      <Link
        to={entityPaths.entity(type, value)}
        className={cx(styles.chip, className)}
        data-entity-type={type}
        {...menu.bind({ type, value })}
      >
        {value}
      </Link>
      {menu.node}
    </>
  );
}
