import { t } from '../../i18n';
import type { BoardModel } from './board';
import styles from './Drawing.module.css';

/**
 * The same facts as the drawing, as text: read by screen readers, and shown as cards under
 * 700 px where the drawing is hidden.
 */
export function StateAlternative({
  model,
  headingLevel = 2,
  withIndicators = false,
}: {
  model: BoardModel;
  headingLevel?: 2 | 3;
  withIndicators?: boolean;
}) {
  const Heading = `h${headingLevel}` as 'h2' | 'h3';
  const { verdict } = model;
  return (
    <div className={styles.alt}>
      <Heading>{verdict.title}</Heading>
      {verdict.count ? <p>{verdict.count}</p> : null}
      {model.state === 'error' ? <p>{t('status.board.unavailable')}</p> : null}
      <ul aria-label={t('status.board.altTitle')} className={styles.altList}>
        {model.modules.map((m) => (
          <li key={m.id} className={styles.altItem} data-module={m.id}>
            <span>
              <span className={styles.altName}>{m.name}</span> ({m.role}): {m.word}
            </span>
            {m.reason ? <span>{m.reason}</span> : null}
            {m.facts.map((fact) => (
              <span key={fact}>{fact}</span>
            ))}
          </li>
        ))}
      </ul>
      {model.providers.length > 0 ? (
        <>
          <p className={styles.altSub}>{t('status.board.altProviders')}</p>
          <ul aria-label={t('status.board.altProviders')} className={styles.altList}>
            {model.providers.map((p) => (
              <li key={p.id} className={styles.altItem}>
                <span>
                  <span className={styles.altName}>{p.name}</span>: {p.word}
                </span>
                {p.detail ? <span>{p.detail}</span> : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {withIndicators && model.indicators.length > 0 ? (
        <>
          <p className={styles.altSub}>{t('status.board.altIndicators')}</p>
          <ul aria-label={t('status.board.altIndicators')} className={styles.altList}>
            {model.indicators.map((i) => (
              <li key={i.id} className={styles.altItem}>
                <span>
                  <span className={styles.altName}>{i.label}</span>: {i.word}
                </span>
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}
