import { useId, useRef, useState } from 'react';
import type { ResultView } from '../../../api/tools';
import {
  Button,
  Checkbox,
  ContextMenu,
  Dialog,
  Icon,
  TextField,
  useContextMenu,
  type MenuItem,
} from '../../../components';
import { t } from '../../../i18n';
import { useCopy } from '../useCopy';
import { toCsv } from './csv';
import styles from './NikActivity.module.css';
import { CommandBox, Pairs, ResultTable, timeOf } from './ResultParts';
import { sortRows, type Sort } from './sortRows';

type TableView = Extract<ResultView, { kind: 'table' }> & {
  meta?: { name: string; value: string }[];
};

interface Props {
  name: string;
  command: string | null;
  /** When, what kind and how it ended. */
  about: string[];
  view: TableView;
  onClose: () => void;
}

/** One result over the whole page: filter, sort, hide columns, copy what is shown. */
export function FullResult({ name, command, about, view, onClose }: Props) {
  const copy = useCopy();
  const menu = useContextMenu<number>();
  const filterRef = useRef<HTMLInputElement>(null);
  const columnsId = useId();
  const [filter, setFilter] = useState('');
  const [sort, setSort] = useState<Sort | null>(null);
  const [hidden, setHidden] = useState<ReadonlySet<number>>(new Set());
  const [choosing, setChoosing] = useState(false);

  const needle = filter.trim().toLowerCase();
  const matching = needle
    ? view.rows.filter((row) =>
        row.some((cell, at) =>
          // As written and as shown.
          `${cell}\n${timeOf(view.columns[at] ?? '', cell) ?? ''}`.toLowerCase().includes(needle),
        ),
      )
    : view.rows;
  const rows = sortRows(matching, sort);
  const shown = view.columns.map((_, at) => at).filter((at) => !hidden.has(at));

  const hide = (column: number, away: boolean) =>
    setHidden((current) => {
      const next = new Set(current);
      if (away) next.add(column);
      else next.delete(column);
      return next;
    });

  /** None, ascending, descending, none. */
  const cycle = (column: number) =>
    setSort((current) =>
      current?.column !== column
        ? { column, direction: 'asc' }
        : current.direction === 'asc'
          ? { column, direction: 'desc' }
          : null,
    );

  const copyShown = () =>
    copy(
      toCsv(
        shown.map((at) => view.columns[at] ?? ''),
        rows.map((row) => shown.map((at) => row[at] ?? '')),
      ),
    );

  const items = (column: number): MenuItem[] => [
    {
      id: 'asc',
      label: t('tools.nik.sortAscending'),
      onSelect: () => setSort({ column, direction: 'asc' }),
    },
    {
      id: 'desc',
      label: t('tools.nik.sortDescending'),
      onSelect: () => setSort({ column, direction: 'desc' }),
    },
    { id: 'none', label: t('tools.nik.clearSort'), disabled: !sort, onSelect: () => setSort(null) },
    {
      id: 'hide',
      label: t('tools.nik.hideColumn'),
      separated: true,
      disabled: shown.length === 1,
      onSelect: () => hide(column, true),
    },
    { id: 'csv', label: t('tools.nik.copyCsv'), onSelect: copyShown },
    ...(command !== null
      ? [{ id: 'command', label: t('tools.nik.copyCommand'), onSelect: () => copy(command) }]
      : []),
  ];

  return (
    <Dialog open onClose={onClose} title={name} variant="full" initialFocusRef={filterRef}>
      <div className={styles.full}>
        {command !== null ? <CommandBox text={command} /> : null}
        <p className={styles.meta}>{about.join(' · ')}</p>
        {view.meta?.length ? (
          <Pairs pairs={view.meta.map((pair) => [pair.name, pair.value])} />
        ) : null}
        <div className={styles.toolbar}>
          <TextField
            ref={filterRef}
            type="search"
            label={t('tools.nik.filterRows')}
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
          />
          <Button
            aria-expanded={choosing}
            aria-controls={columnsId}
            onClick={() => setChoosing(!choosing)}
          >
            {t('tools.nik.chooseColumns')}
          </Button>
          <Button onClick={copyShown}>{t('tools.nik.copyCsv')}</Button>
          {command !== null ? (
            <Button onClick={() => copy(command)}>{t('tools.nik.copyCommand')}</Button>
          ) : null}
        </div>
        <div
          id={columnsId}
          className={styles.columns}
          role="group"
          aria-label={t('tools.nik.chooseColumns')}
          hidden={!choosing}
          style={choosing ? undefined : { display: 'none' }}
        >
          {view.columns.map((column, at) => (
            <Checkbox
              key={at}
              label={column}
              checked={!hidden.has(at)}
              disabled={shown.length === 1 && !hidden.has(at)}
              onChange={(event) => hide(at, !event.target.checked)}
            />
          ))}
        </div>
        <ResultTable
          label={t('tools.nik.table', { name })}
          columns={view.columns}
          rows={rows}
          shown={shown}
          headerProps={(at) => ({
            ...menu.bind(at),
            'aria-sort':
              sort?.column !== at ? 'none' : sort.direction === 'asc' ? 'ascending' : 'descending',
          })}
          header={(column, at) => (
            <button type="button" className={styles.sort} onClick={() => cycle(at)}>
              {column}
              <Icon name="sort" size={14} />
            </button>
          )}
        />
        <p className={styles.muted} role="status">
          {rows.length === 0 && needle
            ? t('tools.nik.noMatch')
            : t('tools.nik.filteredRows', { shown: rows.length, total: view.total })}
        </p>
        <ContextMenu menu={menu} label={t('tools.nik.columnMenu')} items={items} />
      </div>
    </Dialog>
  );
}
