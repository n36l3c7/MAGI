import { locale, dictionary, t } from '../../i18n';
import type { ModuleLevel } from '../../api/types';

const reasons: Readonly<Record<string, string>> = dictionary.status.reasons;

/** The backend's written reason, localised; a generic sentence for a reason not in the table. */
export function reasonText(label: string, status: ModuleLevel): string {
  return reasons[label] ?? t(`status.reasonFallback.${status}`);
}

/** Seconds as a short written duration ("45 s", "3 min", "2 h"). */
export function formatAge(seconds: number): string {
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${Math.round(seconds / 3600)} h`;
}

const RERANK_STATES = ['off', 'not_loaded', 'loading', 'loaded', 'unavailable'] as const;

export function rerankStateText(state: string | null): string {
  const known = RERANK_STATES.find((s) => s === state);
  return known ? t(`status.details.melchior.rerankState.${known}`) : (state ?? '—');
}

const PERIOD_SECONDS = { '24h': 86_400, '7d': 604_800, '30d': 2_592_000 } as const;

/**
 * What to show first for a period: when most of it was not observed, "non noto" leads and
 * the share of the known time comes second, so that a few good minutes never read as 100%.
 */
export function uptimeParts(
  period: keyof typeof PERIOD_SECONDS,
  percent: number | null,
  unknownSeconds: number,
): { main: string; known: string | null } {
  if (percent !== null && unknownSeconds > PERIOD_SECONDS[period] / 2) {
    return { main: uptimeText(null), known: uptimeText(percent) };
  }
  return { main: uptimeText(percent), known: null };
}

/** "99,9%"; "non noto" when nothing was observed. Unknown time never counts as up. */
export function uptimeText(percent: number | null): string {
  return percent === null
    ? t('status.uptime.unknown')
    : `${new Intl.NumberFormat(locale, { maximumFractionDigits: 3 }).format(percent)}%`;
}
