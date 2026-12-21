import { paths } from '../../app/paths';

/** Print pages live outside the shell, next to the page they print. */
export const sessionPrintPath = (id: string) =>
  `${paths.sessions}/${encodeURIComponent(id)}/stampa`;

export const documentPrintPath = (id: string, version?: number) =>
  `${paths.resources}/documenti/${encodeURIComponent(id)}/stampa${
    version !== undefined ? `?version=${version}` : ''
  }`;

/** "Stampa / PDF" opens the print page in a new tab, so the page the reader is on stays. */
export function openPrintTab(path: string): void {
  window.open(path, '_blank', 'noopener');
}
