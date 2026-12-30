import { useEffect, useRef, type KeyboardEvent } from 'react';
import type { DocumentSummary } from '../../api/types';
import { t } from '../../i18n';
import styles from './Explorer.module.css';
import type { Selection } from './useSelection';

export function SelectRow({
  doc,
  page,
  selection,
}: {
  doc: DocumentSummary;
  page: readonly DocumentSummary[];
  selection: Selection;
}) {
  return (
    <label className={styles.check}>
      <input
        type="checkbox"
        aria-label={t('resources.bulk.selectNamed', { title: doc.title })}
        checked={selection.has(doc.id)}
        onChange={(event) =>
          selection.toggle(doc, page, (event.nativeEvent as MouseEvent).shiftKey === true)
        }
      />
    </label>
  );
}

export function SelectPage({
  page,
  selection,
}: {
  page: readonly DocumentSummary[];
  selection: Selection;
}) {
  const ref = useRef<HTMLInputElement>(null);
  const chosen = page.filter((d) => selection.has(d.id)).length;
  const all = page.length > 0 && chosen === page.length;
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = chosen > 0 && !all;
  });
  return (
    <label className={styles.check}>
      <input
        ref={ref}
        type="checkbox"
        aria-label={t('resources.bulk.selectPage')}
        checked={all}
        disabled={page.length === 0}
        onChange={() => selection.setAll(page, !all)}
      />
    </label>
  );
}

/** Ctrl/Cmd+A in the table selects the page, Escape clears. For the element around both. */
export function selectionKeys(page: readonly DocumentSummary[], selection: Selection) {
  return (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    // Fields being written in keep their own keys.
    if (event.defaultPrevented || target.matches('input:not([type="checkbox"]), textarea')) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'a') {
      if (!target.closest('table')) return;
      event.preventDefault();
      selection.setAll(page, true);
    } else if (event.key === 'Escape' && selection.size > 0) {
      event.preventDefault();
      selection.clear();
    }
  };
}
