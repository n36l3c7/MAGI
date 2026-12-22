import type { TemplateApplied } from '../../api/types';
import { Button } from '../../components';
import { t, type StringKey } from '../../i18n';
import styles from './Templates.module.css';

const COUNTS: readonly [keyof TemplateApplied, StringKey][] = [
  ['collections_dropped', 'teamwork.templates.droppedCollections'],
  ['pins_unavailable', 'teamwork.templates.droppedUnavailable'],
  ['pins_not_allowed', 'teamwork.templates.droppedNotAllowed'],
  ['pins_over_limit', 'teamwork.templates.droppedOverLimit'],
];

/** Says what a new session could not take from its template; nothing when it took all. */
export function TemplateNotice({
  applied,
  onClose,
}: {
  applied: TemplateApplied;
  onClose: () => void;
}) {
  const lines = COUNTS.filter(([key]) => Number(applied[key]) > 0).map(([key, text]) =>
    t(text, { count: Number(applied[key]) }),
  );
  if (lines.length === 0) return null;
  return (
    <div role="status" className={styles.notice}>
      <p>{t('teamwork.templates.dropped')}</p>
      <ul>
        {lines.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      <Button size="sm" variant="ghost" onClick={onClose}>
        {t('common.close')}
      </Button>
    </div>
  );
}
