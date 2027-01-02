import { Link } from 'react-router-dom';
import { cx, type MenuItem } from '../../components';
import styles from './EntityChip.module.css';
import { entityPaths } from './paths';
import { useEntityMenu } from './useEntityMenu';

interface EntityChipProps {
  type: string;
  value: string;
  className?: string;
  /** Rows placed first, for what can be done with the row the chip is in. */
  before?: readonly MenuItem[];
}

/**
 * An indicator as text (never HTML): mono, dotted orange underline, a link to its page and a
 * context menu with copy, neutralised copy, search in documents and new session.
 */
export function EntityChip({ type, value, className, before }: EntityChipProps) {
  const menu = useEntityMenu(before?.length ? { before: () => before } : {});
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
