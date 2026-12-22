import { it, t } from '../../i18n';
import type { ModuleLevel } from '../../api/types';

const reasons: Readonly<Record<string, string>> = it.status.reasons;

/** The backend's written reason in Italian; a generic sentence for a reason not in the table. */
export function reasonText(label: string, status: ModuleLevel): string {
  return reasons[label] ?? t(`status.reasonFallback.${status}`);
}

/** Seconds as a short written duration ("45 s", "3 min", "2 h"). */
export function formatAge(seconds: number): string {
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${Math.round(seconds / 3600)} h`;
}

/** "99,9%"; "non noto" when nothing was observed. Unknown time never counts as up. */
export function uptimeText(percent: number | null): string {
  return percent === null
    ? t('status.uptime.unknown')
    : `${new Intl.NumberFormat('it-IT', { maximumFractionDigits: 3 }).format(percent)}%`;
}
