import { locale } from '../../i18n';

/** Compact localised stamps for the mono header strips. */
const time = new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit' });
const day = new Intl.DateTimeFormat(locale, { day: '2-digit', month: '2-digit' });

/** `14:05` today, `03/12 14:05` before; empty when the date is unusable. */
export function formatStamp(iso: string | null | undefined, now: Date = new Date()): string {
  const date = new Date(iso ?? '');
  if (Number.isNaN(date.getTime())) return '';
  if (date.toDateString() === now.toDateString()) return time.format(date);
  return `${day.format(date)} ${time.format(date)}`;
}

/** `14:05` today, `03/12` before. */
export function formatShortStamp(iso: string | null | undefined, now: Date = new Date()): string {
  const date = new Date(iso ?? '');
  if (Number.isNaN(date.getTime())) return '';
  return (date.toDateString() === now.toDateString() ? time : day).format(date);
}
