/** One line of an audit event's details: `key: value` as plain text. */
export interface DetailLine {
  key: string;
  value: string;
}

function show(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === null || typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return '';
  }
}

/** Details as text lines. Everything is a string: React renders it as text, never as markup. */
export function detailLines(details: Record<string, unknown> | null | undefined): DetailLine[] {
  if (!details || typeof details !== 'object') return [];
  return Object.entries(details).map(([key, value]) => ({ key, value: show(value) }));
}
