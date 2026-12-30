import {
  USAGE_PURPOSES,
  type UsageGroup,
  type UsageItem,
  type UsageReport,
} from '../../api/governance';
import { locale, t, type StringKey } from '../../i18n';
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
export function formatCost(cost: string | number | null | undefined, currency: string): string {
  if (cost === null || cost === undefined) return '—';
  const amount = Number(cost);
  if (Number.isNaN(amount)) return '—';
  try {
    return new Intl.NumberFormat(locale, {
      style: 'currency',
      currency,
      maximumFractionDigits: 4,
    }).format(amount);
  } catch {
    return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 4 }).format(amount)} ${currency}`;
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
  purpose: () => t('governance.usage.groupPurpose'),
};

/** The interface name of a purpose of a model call; an unknown one as received. */
export function purposeLabel(key: string): string {
  return (USAGE_PURPOSES as readonly string[]).includes(key)
    ? t(`governance.usage.purposes.${key}` as StringKey)
    : key;
}

/** One tab-separated line with the values of a row, for the clipboard. */
export function rowText(item: UsageItem, currency: string, group: UsageGroup = 'day'): string {
  return [
    itemLabel(item, group),
    formatNumber(item.answers),
    formatNumber(item.calls ?? 0),
    formatNumber(item.input_tokens),
    formatNumber(item.output_tokens),
    formatCost(item.cost, currency),
  ].join('\t');
}

/** The name of a group; a deleted user is flagged by the server. */
export function itemLabel(item: UsageItem, group: UsageGroup): string {
  if (group === 'purpose') return purposeLabel(item.key);
  if (group === 'user' && item.deleted) return t('governance.usage.deletedUser');
  const label = item.label?.trim();
  if (label) return label;
  return group === 'user' ? t('governance.usage.deletedUser') : item.key;
}
