import { paths } from '../../app/paths';

/** Print pages live outside the shell, next to the page they print. */
export function sessionPrintPath(
  id: string,
  { answerId, sources = true }: { answerId?: string; sources?: boolean } = {},
): string {
  const query = new URLSearchParams();
  if (answerId) query.set('answer', answerId);
  if (!sources) query.set('sources', '0');
  const text = query.toString();
  return `${paths.sessions}/${encodeURIComponent(id)}/print${text ? `?${text}` : ''}`;
}

export const documentPrintPath = (id: string, version?: number) =>
  `${paths.resources}/documents/${encodeURIComponent(id)}/print${
    version !== undefined ? `?version=${version}` : ''
  }`;

/** "Stampa / PDF" opens the print page in a new tab, so the page the reader is on stays. */
export function openPrintTab(path: string): void {
  window.open(path, '_blank', 'noopener');
}
