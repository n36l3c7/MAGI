import { Switch } from '../../components';
import { t } from '../../i18n';
import { ChipPopover } from './ChipPopover';
import styles from './KnowledgeChip.module.css';

interface Props {
  value: boolean;
  /** Absent: the caller cannot change it (not the owner), the chip only informs. */
  onChange?: ((value: boolean) => void) | undefined;
  pending?: boolean;
  error?: string | null | undefined;
}

/**
 * "Conoscenza del modello: sì/no": whether the model may answer from its own knowledge when
 * sources are missing (it always says so). A chip with a short explanation; the owner flips it.
 */
export function KnowledgeChip({ value, onChange, pending, error }: Props) {
  const chip = t(value ? 'sessions.knowledge.chipOn' : 'sessions.knowledge.chipOff');
  return (
    <ChipPopover label={t('sessions.knowledge.label')} chip={chip} accessibleName={chip}>
      <p className={styles.explain}>{t('sessions.knowledge.explain')}</p>
      {onChange ? (
        <Switch
          label={t('sessions.knowledge.switchLabel')}
          checked={value}
          disabled={pending}
          onChange={(event) => onChange(event.target.checked)}
        />
      ) : (
        <p className={styles.explain}>{t('sessions.knowledge.ownerOnly')}</p>
      )}
      {error ? (
        <p role="alert" className={styles.error}>
          {error}
        </p>
      ) : null}
    </ChipPopover>
  );
}
