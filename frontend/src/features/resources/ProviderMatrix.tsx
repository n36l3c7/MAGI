import { AtFieldMark, Checkbox } from '../../components';
import { t } from '../../i18n';
import styles from './fields.module.css';

export interface ProviderOption {
  id: string;
  name: string;
}

interface ProviderMatrixProps {
  legend: string;
  hint?: string;
  options: readonly ProviderOption[];
  value: readonly string[];
  onChange: (ids: string[]) => void;
  disabled?: boolean;
  /** Providers that are not ticked get the AT FIELD mark (they cannot read the material). */
  markExcluded?: boolean;
}

/** One checkbox per provider, in a fieldset: the allowed providers of a collection or document. */
export function ProviderMatrix({
  legend,
  hint,
  options,
  value,
  onChange,
  disabled,
  markExcluded,
}: ProviderMatrixProps) {
  const toggle = (id: string, checked: boolean) => {
    const next = checked ? [...value, id] : value.filter((v) => v !== id);
    onChange(options.map((o) => o.id).filter((optionId) => next.includes(optionId)));
  };
  return (
    <fieldset className={styles.fieldset} disabled={disabled}>
      <legend className={styles.legend}>{legend}</legend>
      {hint ? <p className={styles.hint}>{hint}</p> : null}
      {options.length === 0 ? <p className={styles.note}>{t('resources.providers.none')}</p> : null}
      {options.map((option) => {
        const checked = value.includes(option.id);
        return (
          <div key={option.id} className={styles.providerRow}>
            <Checkbox
              label={option.name}
              checked={checked}
              onChange={(e) => toggle(option.id, e.target.checked)}
            />
            {markExcluded && !checked ? (
              <span>
                <AtFieldMark />{' '}
                <span className={styles.hint}>{t('resources.providers.blocked')}</span>
              </span>
            ) : null}
          </div>
        );
      })}
    </fieldset>
  );
}
