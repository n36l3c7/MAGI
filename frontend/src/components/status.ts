import { t } from '../i18n';

export type StatusLevel = 'operational' | 'degraded' | 'down' | 'unknown';

export function statusText(level: StatusLevel): string {
  return t(`statusLevel.${level}`);
}

/** The worst of several levels: down, then degraded, then unknown, then operational. */
export function worstStatus(levels: readonly StatusLevel[]): StatusLevel {
  if (levels.includes('down')) return 'down';
  if (levels.includes('degraded')) return 'degraded';
  if (levels.includes('unknown') || levels.length === 0) return 'unknown';
  return 'operational';
}
