export interface Sort {
  column: number;
  direction: 'asc' | 'desc';
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

function compare(a: string, b: string): number {
  const x = a.trim() === '' ? NaN : Number(a);
  const y = b.trim() === '' ? NaN : Number(b);
  if (!Number.isNaN(x) && !Number.isNaN(y)) return x - y;
  // Numbers before text, so that a mixed column has one order.
  if (!Number.isNaN(x) || !Number.isNaN(y)) return Number.isNaN(x) ? 1 : -1;
  return collator.compare(a, b);
}

/** Stable: rows that compare equal keep the order of the answer. No sort, no change. */
export function sortRows<Row extends readonly string[]>(rows: readonly Row[], sort: Sort | null) {
  if (!sort) return [...rows];
  const sign = sort.direction === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) => sign * compare(a[sort.column] ?? '', b[sort.column] ?? ''));
}
