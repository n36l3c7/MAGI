import { useRef, useState } from 'react';
import type { DocumentSummary, Uuid } from '../../api/types';

/**
 * The documents selected in a list. They are kept as they were when selected, so the
 * selection survives a sort that moves some of them to another page. `resetKey` names what
 * the list shows: when it changes, the selection is dropped.
 */
export function useSelection(resetKey: string) {
  const [items, setItems] = useState<ReadonlyMap<Uuid, DocumentSummary>>(new Map());
  const [seen, setSeen] = useState(resetKey);
  const anchor = useRef<Uuid | null>(null);
  if (seen !== resetKey) {
    setSeen(resetKey);
    setItems(new Map());
  }

  const change = (docs: readonly DocumentSummary[], selected: boolean) =>
    setItems((current) => {
      const next = new Map(current);
      for (const doc of docs) {
        if (selected) next.set(doc.id, doc);
        else next.delete(doc.id);
      }
      return next;
    });

  /** One document, or with `range` every one of `page` from the last one chosen to it. */
  const toggle = (doc: DocumentSummary, page: readonly DocumentSummary[], range = false) => {
    const from = page.findIndex((d) => d.id === anchor.current);
    const to = page.findIndex((d) => d.id === doc.id);
    if (range && from >= 0 && to >= 0) {
      change(page.slice(Math.min(from, to), Math.max(from, to) + 1), true);
      return;
    }
    anchor.current = doc.id;
    change([doc], !items.has(doc.id));
  };

  return {
    items,
    size: items.size,
    has: (id: Uuid) => items.has(id),
    toggle,
    setAll: change,
    clear: () => setItems(new Map()),
    remove: (id: Uuid) =>
      setItems((current) => {
        const next = new Map(current);
        next.delete(id);
        return next;
      }),
    /** Only these stay selected. */
    keep: (ids: ReadonlySet<Uuid>) =>
      setItems((current) => new Map([...current].filter(([id]) => ids.has(id)))),
  };
}

export type Selection = ReturnType<typeof useSelection>;
