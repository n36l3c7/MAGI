import { t } from '../i18n';
import { cx } from './cx';
import { Logo } from './Logo';
import styles from './BootSequence.module.css';

export interface BootStep {
  id: string;
  /** Module name. */
  name: string;
  /** What is really being done. */
  task: string;
  done: boolean;
  /** Real duration, when the step is done and was measured. */
  ms: number | null;
}

/** The start screen: the wordmark, one plate per module lighting up, a segmented bar. */
export function BootSequence({ steps }: { steps: readonly BootStep[] }) {
  return (
    <div className={styles.screen} role="status" aria-label={t('boot.label')} data-testid="boot">
      <Logo size="lg" />
      <ul className={styles.plates}>
        {steps.map((step) => (
          <li
            key={step.id}
            className={cx(styles.plate, step.done && styles.done)}
            data-done={step.done}
          >
            <span className={styles.name}>{step.name}</span>
            <span className={styles.task}>{step.task}</span>
            <span className={styles.time}>
              {step.done
                ? step.ms === null
                  ? t('boot.done')
                  : t('boot.ms', { ms: step.ms })
                : t('boot.running')}
            </span>
          </li>
        ))}
      </ul>
      <div className={styles.bar} aria-hidden="true">
        {steps.map((step) => (
          <span key={step.id} className={cx(styles.segment, step.done && styles.filled)} />
        ))}
      </div>
    </div>
  );
}
