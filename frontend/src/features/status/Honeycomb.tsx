import type { HTMLAttributes, ReactNode } from 'react';
import styles from './Honeycomb.module.css';

export interface HexCell {
  id: string;
  name: string;
  detail: string;
  /** Colour class: a status level, or `data` for plain information. */
  tone: 'ok' | 'degraded' | 'down' | 'unknown' | 'data';
  /** Extra attributes: context-menu handlers, `data-*`, `tabIndex`, `title`. */
  props?: HTMLAttributes<HTMLLIElement> & Record<`data-${string}`, string>;
}

/** Rows of three and two, so the cells interlock with a real gutter and never touch. */
function rows<T>(items: readonly T[]): T[][] {
  const out: T[][] = [];
  for (let start = 0, size = 3; start < items.length; start += size, size = size === 3 ? 2 : 3) {
    out.push(items.slice(start, start + size));
  }
  return out;
}

export function Honeycomb({ label, cells }: { label: string; cells: readonly HexCell[] }) {
  const content = (cell: HexCell): ReactNode => (
    <li key={cell.id} className={styles.cell} {...cell.props}>
      <span className={`${styles.shape} ${styles[cell.tone]}`}>
        <span className={styles.name}>{cell.name}</span>
        <span className={styles.detail}>{cell.detail}</span>
      </span>
    </li>
  );
  return (
    <div className={styles.comb}>
      {rows(cells).map((row) => (
        <ul key={row[0]?.id} className={styles.row} aria-label={label}>
          {row.map(content)}
        </ul>
      ))}
    </div>
  );
}
