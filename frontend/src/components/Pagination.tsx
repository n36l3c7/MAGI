import { t } from '../i18n';
import { Button } from './Button';
import styles from './Pagination.module.css';

interface PaginationProps {
  total: number;
  limit: number;
  offset: number;
  /** Called with the new offset. */
  onChange: (offset: number) => void;
}

export function Pagination({ total, limit, offset, onChange }: PaginationProps) {
  if (total <= 0) return null;
  const from = offset + 1;
  const to = Math.min(offset + limit, total);
  const hasPrevious = offset > 0;
  const hasNext = offset + limit < total;
  return (
    <nav className={styles.nav} aria-label={t('common.pagination')}>
      <p className={styles.range} aria-live="polite">
        {t('common.pageRange', { from, to, total })}
      </p>
      <div className={styles.buttons}>
        <Button
          size="sm"
          disabled={!hasPrevious}
          onClick={() => onChange(Math.max(0, offset - limit))}
        >
          {t('common.previousPage')}
        </Button>
        <Button size="sm" disabled={!hasNext} onClick={() => onChange(offset + limit)}>
          {t('common.nextPage')}
        </Button>
      </div>
    </nav>
  );
}
