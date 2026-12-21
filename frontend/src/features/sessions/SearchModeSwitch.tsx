import { t } from '../../i18n';
import styles from './ContentSearch.module.css';

export type SearchMode = 'titles' | 'content';

/** "Titoli / Contenuto": two real buttons, the pressed one is the current mode. */
export function SearchModeSwitch({
  mode,
  onChange,
}: {
  mode: SearchMode;
  onChange: (mode: SearchMode) => void;
}) {
  return (
    <div className={styles.modeSwitch}>
      <span className={styles.modeLabel} id="search-mode-label">
        {t('sessionSearch.modeLabel')}
      </span>
      <div role="group" aria-labelledby="search-mode-label" className={styles.modeGroup}>
        <button
          type="button"
          className={styles.modeButton}
          aria-pressed={mode === 'titles'}
          onClick={() => onChange('titles')}
        >
          {t('sessionSearch.modeTitles')}
        </button>
        <button
          type="button"
          className={styles.modeButton}
          aria-pressed={mode === 'content'}
          onClick={() => onChange('content')}
        >
          {t('sessionSearch.modeContent')}
        </button>
      </div>
    </div>
  );
}
