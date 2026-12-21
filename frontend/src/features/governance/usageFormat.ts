import type { UsageGroup, UsageItem, UsageReport } from '../../api/governance';
import { t } from '../../i18n';
import { formatNumber } from '../../lib/format';

const pad = (n: number) => String(n).padStart(2, '0');

/** `YYYY-MM-DD` of a local date. */
export function isoDay(date: Date): string {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The current month: the first day and today. */
export function currentMonth(now: Date = new Date()): { from: string; to: string } {
  return { from: isoDay(new Date(now.getFullYear(), now.getMonth(), 1)), to: isoDay(now) };
}

/** Money with its currency code; "—" when there is no figure (a price is missing). */
export function formatCost(cost: number | null | undefined, currency: string): string {
  if (cost === null || cost === undefined) return '—';
  try {
    return new Intl.NumberFormat('it-IT', {
      style: 'currency',
      currency,
      maximumFractionDigits: 4,
    }).format(cost);
  } catch {
    return `${new Intl.NumberFormat('it-IT', { maximumFractionDigits: 4 }).format(cost)} ${currency}`;
  }
}

/** True when some answers could not be priced. */
export function hasMissingPrice(report: UsageReport): boolean {
  return report.totals.cost === null || report.items.some((item) => item.cost === null);
}

export const GROUP_LABEL: Record<UsageGroup, () => string> = {
  day: () => t('governance.usage.groupDay'),
  provider: () => t('governance.usage.groupProvider'),
  model: () => t('governance.usage.groupModel'),
  user: () => t('governance.usage.groupUser'),
};

/** One tab-separated line with the values of a row, for the clipboard. */
export function rowText(item: UsageItem, currency: string): string {
  return [
    item.label || item.key,
    formatNumber(item.answers),
    formatNumber(item.input_tokens),
    formatNumber(item.output_tokens),
    formatCost(item.cost, currency),
  ].join('\t');
}
