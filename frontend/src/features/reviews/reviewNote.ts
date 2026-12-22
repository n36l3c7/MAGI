import { t } from '../../i18n';
import { formatDate } from '../../lib/format';

/** What to say beside a source or a document past its review date; null when it is not. */
export function reviewNote(item: {
  review_overdue?: boolean | undefined;
  last_reviewed_at?: string | null | undefined;
}): string | null {
  if (!item.review_overdue) return null;
  return item.last_reviewed_at
    ? t('teamwork.review.notReviewedSince', { date: formatDate(item.last_reviewed_at) })
    : t('teamwork.review.overdue');
}
