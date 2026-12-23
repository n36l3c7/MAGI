import type { Uuid, Variant } from '../../../api/types';
import { IconButton } from '../../../components';
import { t } from '../../../i18n';
import styles from './variants.module.css';

interface Props {
  variants: readonly Variant[];
  currentId: Uuid;
  onSelect: (id: Uuid) => void;
}

/** "‹ 2 / 3 ›" under an answer that was asked more than once. */
export function VariantSwitcher({ variants, currentId, onSelect }: Props) {
  const index = Math.max(
    0,
    variants.findIndex((v) => v.id === currentId),
  );
  const at = (i: number) => variants[i];
  return (
    <span className={styles.switcher} role="group" aria-label={t('sessions.variants.group')}>
      <IconButton
        icon="chevron-left"
        label={t('sessions.variants.previous')}
        disabled={index === 0}
        onClick={() => onSelect(at(index - 1)!.id)}
      />
      <span aria-live="polite">
        {t('sessions.variants.position', { current: index + 1, total: variants.length })}
      </span>
      <IconButton
        icon="chevron-right"
        label={t('sessions.variants.next')}
        disabled={index >= variants.length - 1}
        onClick={() => onSelect(at(index + 1)!.id)}
      />
    </span>
  );
}
