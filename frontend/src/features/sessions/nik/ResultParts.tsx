import { useState, type HTMLAttributes, type ReactNode } from 'react';
import { Button, ContextMenu, cx, useContextMenu } from '../../../components';
import { t } from '../../../i18n';
import styles from './NikActivity.module.css';

export type Pair = [name: string, value: string];

export function Pairs({ pairs, label }: { pairs: Pair[]; label?: string }) {
  return (
    <p className={styles.pairs} aria-label={label}>
      {pairs.map(([key, value], index) => (
        <span key={index}>
          {key}: {value}
        </span>
      ))}
    </p>
  );
}

/** A command line: wrapped, or on its own lines with a horizontal scroll. */
export function CommandBox({
  text,
  wrap: given,
  onWrap,
}: {
  text: string;
  /** Given with `onWrap` when a menu outside the box switches it too. */
  wrap?: boolean;
  onWrap?: (wrap: boolean) => void;
}) {
  const [own, setOwn] = useState(true);
  const wrap = given ?? own;
  const setWrap = onWrap ?? setOwn;
  return (
    <div className={styles.command}>
      <Button size="sm" variant="ghost" onClick={() => setWrap(!wrap)}>
        {t(wrap ? 'tools.nik.noWrap' : 'tools.nik.wrap')}
      </Button>
      {/* Focusable, so that the keyboard can scroll it. */}
      <pre
        className={cx(styles.pre, !wrap && styles.noWrap)}
        aria-label={t('tools.nik.command')}
        // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
        tabIndex={0}
      >
        {text}
      </pre>
    </div>
  );
}

const TIME_COLUMN = /^time(stamp)?$|(_time|Time)$/;

/** The UTC date and time of a cell of epoch milliseconds, else null. */
export function timeOf(column: string, cell: string): string | null {
  // Thirteen digits before the point: from 10^12 up to 10^13.
  if (!TIME_COLUMN.test(column) || !/^[1-9]\d{12}(\.\d+)?$/.test(cell)) return null;
  return `${new Date(Math.floor(Number(cell))).toISOString().slice(0, 19).replace('T', ' ')}Z`;
}

/** Longer than this, a value wraps; a date or an identifier stays on one line. */
const LONG = 48;
/** Longer than this it may not fit in four lines: it is cut and can be opened. */
const CLAMPED = 4 * LONG;
const DATE = /^\d{4}-\d{2}-\d{2}([T ][\d:.,]+)?\s?(Z|[+-]\d{2}:?\d{2})?$/;

function CellValue({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const menu = useContextMenu<null>();
  const lines = text.split('\n').length;
  if ((text.length <= LONG && lines === 1) || DATE.test(text)) return text;
  if (text.length <= CLAMPED && lines <= 4) return <span className={styles.long}>{text}</span>;
  const toggle = () => setOpen(!open);
  return (
    <>
      <button
        type="button"
        className={cx(styles.long, styles.cell)}
        aria-expanded={open}
        title={text}
        onClick={toggle}
        {...menu.bind(null)}
      >
        <span className={cx(!open && styles.clamped)}>{text}</span>
      </button>
      <ContextMenu
        menu={menu}
        label={t('tools.nik.cellMenu')}
        items={() => [
          {
            id: 'toggle',
            label: t(open ? 'tools.nik.collapseCell' : 'tools.nik.expandCell'),
            onSelect: toggle,
          },
        ]}
      />
    </>
  );
}

interface TableProps {
  label: string;
  columns: readonly string[];
  rows: readonly (readonly string[])[];
  /** Which columns to draw, by position; all of them when absent. */
  shown?: readonly number[];
  /** What stands in the header of a column instead of its name. */
  header?: (column: string, at: number) => ReactNode;
  headerProps?: (at: number) => HTMLAttributes<HTMLTableCellElement>;
}

/** Rows of another system, as plain text, scrolling in their own box. */
export function ResultTable({ label, columns, rows, shown, header, headerProps }: TableProps) {
  const visible = shown ?? columns.map((_, index) => index);
  return (
    // Focusable, so that the keyboard can scroll it.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
    <div className={styles.scroll} role="region" aria-label={label} tabIndex={0}>
      <table className={styles.table}>
        <caption className="sr-only">{label}</caption>
        <thead>
          <tr>
            {visible.map((at) => (
              <th key={at} scope="col" {...headerProps?.(at)}>
                {header ? header(columns[at] ?? '', at) : columns[at]}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={index}>
              {visible.map((at) => {
                const cell = row[at] ?? '';
                const time = timeOf(columns[at] ?? '', cell);
                return (
                  <td key={at} title={time === null ? undefined : cell}>
                    <CellValue key={cell} text={time ?? cell} />
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
