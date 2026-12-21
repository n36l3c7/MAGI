import type { HTMLAttributes, ReactNode } from 'react';
import { t } from '../i18n';
import { cx } from './cx';
import { Icon } from './icons';
import styles from './Table.module.css';

export type SortDirection = 'asc' | 'desc';
export interface SortState {
  key: string;
  direction: SortDirection;
}

export interface Column<T> {
  key: string;
  header: ReactNode;
  /** Plain-text header for the sort button's accessible name. */
  headerText?: string;
  render: (row: T) => ReactNode;
  sortable?: boolean;
  align?: 'left' | 'right';
  /** Cell content is data (ids, hashes, scores): use the data font. */
  mono?: boolean;
}

interface DataTableProps<T> {
  columns: readonly Column<T>[];
  rows: readonly T[];
  getRowKey: (row: T) => string;
  /** Visible caption, also the table's accessible name. */
  caption: string;
  sort?: SortState | null;
  onSortChange?: (sort: SortState) => void;
  /** Shown when there are no rows. */
  empty?: ReactNode;
  /**
   * Extra attributes for a row: `onContextMenu` from `useContextMenu`, `onClick`, a `data-*`
   * marker. A row with `aria-selected` is drawn as the selected one (orange bar).
   */
  getRowProps?: (row: T) => HTMLAttributes<HTMLTableRowElement> | undefined;
}

export function DataTable<T>({
  columns,
  rows,
  getRowKey,
  caption,
  sort,
  onSortChange,
  empty,
  getRowProps,
}: DataTableProps<T>) {
  return (
    <div className={styles.scroll}>
      <table className={styles.table}>
        <caption className={styles.caption}>{caption}</caption>
        <thead>
          <tr>
            {columns.map((column) => {
              const active = sort?.key === column.key;
              const ariaSort = active
                ? sort.direction === 'asc'
                  ? 'ascending'
                  : 'descending'
                : undefined;
              const name =
                column.headerText ??
                (typeof column.header === 'string' ? column.header : column.key);
              return (
                <th
                  key={column.key}
                  scope="col"
                  aria-sort={column.sortable ? (ariaSort ?? 'none') : undefined}
                  className={cx(column.align === 'right' && styles.right)}
                >
                  {column.sortable && onSortChange ? (
                    <button
                      type="button"
                      className={styles.sortButton}
                      aria-label={
                        t('common.sortBy', { column: name }) +
                        (active
                          ? `, ${t(sort.direction === 'asc' ? 'common.sortedAscending' : 'common.sortedDescending')}`
                          : '')
                      }
                      onClick={() =>
                        onSortChange({
                          key: column.key,
                          direction: active && sort.direction === 'asc' ? 'desc' : 'asc',
                        })
                      }
                    >
                      {column.header}
                      <Icon name="sort" size={14} />
                    </button>
                  ) : (
                    column.header
                  )}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 && empty ? (
            <tr>
              <td colSpan={columns.length} className={styles.empty}>
                {empty}
              </td>
            </tr>
          ) : (
            rows.map((row) => {
              const rowProps = getRowProps?.(row);
              return (
                <tr
                  key={getRowKey(row)}
                  {...rowProps}
                  className={cx(
                    styles.row,
                    rowProps?.onClick && styles.clickable,
                    rowProps?.className,
                  )}
                >
                  {columns.map((column) => (
                    <td
                      key={column.key}
                      className={cx(
                        column.align === 'right' && styles.right,
                        column.mono && styles.mono,
                      )}
                    >
                      {column.render(row)}
                    </td>
                  ))}
                </tr>
              );
            })
          )}
        </tbody>
      </table>
    </div>
  );
}
