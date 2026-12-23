import { paths } from '../../app/paths';

/** Print pages live outside the shell, next to the page they print. */
export function sessionPrintPath(
  id: string,
  { answerId, sources = true }: { answerId?: string; sources?: boolean } = {},
): string {
  const query = new URLSearchParams();
  if (answerId) query.set('risposta', answerId);
  if (!sources) query.set('fonti', '0');
  const text = query.toString();
  return `${paths.sessions}/${encodeURIComponent(id)}/stampa${text ? `?${text}` : ''}`;
}

export const documentPrintPath = (id: string, version?: number) =>
  `${paths.resources}/documenti/${encodeURIComponent(id)}/stampa${
    version !== undefined ? `?version=${version}` : ''
  }`;

/** "Stampa / PDF" opens the print page in a new tab, so the page the reader is on stays. */
export function openPrintTab(path: string): void {
  window.open(path, '_blank', 'noopener');
}
