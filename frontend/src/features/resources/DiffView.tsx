import { diffLines, diffWordsWithSpace } from 'diff';
import { useMemo, useState } from 'react';
import { Checkbox } from '../../components';
import { t } from '../../i18n';
import styles from './Diff.module.css';

interface Word {
  text: string;
  changed: boolean;
}

export type DiffRow =
  | { kind: 'same'; text: string }
  | { kind: 'removed'; text: string; words?: Word[] }
  | { kind: 'added'; text: string; words?: Word[] };

const splitLines = (value: string): string[] => {
  const parts = value.split('\n');
  if (parts[parts.length - 1] === '') parts.pop();
  return parts;
};

/** Words of one side of a changed line: the common words plain, the others marked. */
function wordsOf(oldLine: string, newLine: string): { removed: Word[]; added: Word[] } {
  const removed: Word[] = [];
  const added: Word[] = [];
  for (const part of diffWordsWithSpace(oldLine, newLine)) {
    if (part.added) added.push({ text: part.value, changed: true });
    else if (part.removed) removed.push({ text: part.value, changed: true });
    else {
      removed.push({ text: part.value, changed: false });
      added.push({ text: part.value, changed: false });
    }
  }
  return { removed, added };
}

/**
 * Line diff of two texts. A block of removed lines followed by a block of added lines is
 * paired line by line and gets a word-level comparison inside each pair.
 */
export function buildDiff(oldText: string, newText: string): DiffRow[] {
  const changes = diffLines(oldText, newText);
  const rows: DiffRow[] = [];
  for (let i = 0; i < changes.length; i++) {
    const change = changes[i]!;
    const next = changes[i + 1];
    if (change.removed && next?.added) {
      const oldLines = splitLines(change.value);
      const newLines = splitLines(next.value);
      const paired = Math.min(oldLines.length, newLines.length);
      const removedRows: DiffRow[] = oldLines.map((text) => ({ kind: 'removed', text }));
      const addedRows: DiffRow[] = newLines.map((text) => ({ kind: 'added', text }));
      for (let p = 0; p < paired; p++) {
        const words = wordsOf(oldLines[p]!, newLines[p]!);
        removedRows[p] = { kind: 'removed', text: oldLines[p]!, words: words.removed };
        addedRows[p] = { kind: 'added', text: newLines[p]!, words: words.added };
      }
      rows.push(...removedRows, ...addedRows);
      i++;
    } else {
      const kind = change.removed ? 'removed' : change.added ? 'added' : 'same';
      for (const text of splitLines(change.value)) rows.push({ kind, text });
    }
  }
  return rows;
}

const CONTEXT = 3;

type Shown = { row: DiffRow; index: number } | { hidden: number; index: number };

/** Hides long runs of unchanged lines, keeping a few lines of context around each change. */
function collapse(rows: readonly DiffRow[]): Shown[] {
  const keep = new Array<boolean>(rows.length).fill(false);
  rows.forEach((row, i) => {
    if (row.kind === 'same') return;
    for (let k = Math.max(0, i - CONTEXT); k <= Math.min(rows.length - 1, i + CONTEXT); k++)
      keep[k] = true;
  });
  const shown: Shown[] = [];
  let hidden = 0;
  rows.forEach((row, i) => {
    if (keep[i]) {
      if (hidden > 0) shown.push({ hidden, index: i - hidden });
      hidden = 0;
      shown.push({ row, index: i });
    } else {
      hidden++;
    }
  });
  if (hidden > 0) shown.push({ hidden, index: rows.length - hidden });
  return shown;
}

const MARK = { same: ' ', removed: '−', added: '+' } as const;

function Cell({ row }: { row: DiffRow }) {
  if (!('words' in row) || !row.words) return <>{row.text}</>;
  return (
    <>
      {row.words.map((word, i) =>
        word.changed ? (
          row.kind === 'added' ? (
            <ins key={i}>{word.text}</ins>
          ) : (
            <del key={i}>{word.text}</del>
          )
        ) : (
          <span key={i}>{word.text}</span>
        ),
      )}
    </>
  );
}

interface DiffViewProps {
  oldText: string;
  newText: string;
  oldLabel: string;
  newLabel: string;
}

export function DiffView({ oldText, newText, oldLabel, newLabel }: DiffViewProps) {
  const [showAll, setShowAll] = useState(false);
  const rows = useMemo(() => buildDiff(oldText, newText), [oldText, newText]);
  const added = rows.filter((r) => r.kind === 'added').length;
  const removed = rows.filter((r) => r.kind === 'removed').length;
  const shown = useMemo<Shown[]>(
    () => (showAll ? rows.map((row, index) => ({ row, index })) : collapse(rows)),
    [rows, showAll],
  );

  if (added === 0 && removed === 0) {
    return <p role="status">{t('resources.versions.identical')}</p>;
  }

  return (
    <div className="stack">
      <p role="status" className={styles.summary}>
        {t('resources.versions.diffSummary', { from: oldLabel, to: newLabel, added, removed })}
      </p>
      <p className={styles.legend}>{t('resources.versions.legend')}</p>
      <Checkbox
        label={t('resources.versions.showUnchanged')}
        checked={showAll}
        onChange={(e) => setShowAll(e.target.checked)}
      />
      <div className={styles.scroll}>
        <table className={styles.diff}>
          <caption className="sr-only">
            {t('resources.versions.diffCaption', { from: oldLabel, to: newLabel })}
          </caption>
          <tbody>
            {shown.map((item) =>
              'hidden' in item ? (
                <tr key={`h${item.index}`} className={styles.gap}>
                  <td colSpan={2}>{t('resources.versions.hiddenLines', { count: item.hidden })}</td>
                </tr>
              ) : (
                <tr key={item.index} className={styles[item.row.kind]}>
                  <td className={styles.mark}>
                    <span aria-hidden="true">{MARK[item.row.kind]}</span>
                    <span className="sr-only">{t(`resources.versions.kind.${item.row.kind}`)}</span>
                  </td>
                  <td className={styles.text}>
                    <Cell row={item.row} />
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
