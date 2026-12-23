import type { Grounding } from '../../api/types';
import { t } from '../../i18n';
import styles from './GroundingTag.module.css';

interface Props {
  grounding: Grounding | null | undefined;
  /** The knowledge switch as it was for that answer. */
  modelKnowledge: boolean | null | undefined;
}

/**
 * Says an answer is not (fully) backed by sources: a dashed mono tag next to the model name.
 * Sourced or unknown answers carry nothing. Never a status colour.
 */
export function GroundingTag({ grounding, modelKnowledge }: Props) {
  if (grounding === 'attachments') {
    return (
      <span
        className={styles.tag}
        title={t('sessions.grounding.attachmentsHint')}
        data-grounding={grounding}
      >
        {t('sessions.grounding.attachments')}
        <span className="sr-only"> — {t('sessions.grounding.attachmentsHint')}</span>
      </span>
    );
  }
  if (grounding !== 'none' && grounding !== 'partial') return null;
  const text =
    grounding === 'partial'
      ? t('sessions.grounding.partial')
      : modelKnowledge === true
        ? t('sessions.grounding.noneKnowledge')
        : t('sessions.grounding.none');
  const hint =
    grounding === 'partial'
      ? t('sessions.grounding.partialHint')
      : modelKnowledge === true
        ? t('sessions.grounding.noneKnowledgeHint')
        : t('sessions.grounding.noneHint');
  return (
    <span className={styles.tag} title={hint} data-grounding={grounding}>
      {text}
      <span className="sr-only"> — {hint}</span>
    </span>
  );
}
