import { t } from '../i18n';
import type { StreamPhase } from '../api/types';
import styles from './PhaseIndicator.module.css';
import { cx } from './cx';

export type PhaseState = 'idle' | 'active' | 'done';
export type PhaseStates = Record<StreamPhase, PhaseState>;

const ORDER: readonly StreamPhase[] = ['melchior', 'at_field', 'balthasar'];

/**
 * Maps the streaming progress to the state of each step. `current` is the last phase
 * event received (null before the first one); `finished` marks the end of the stream.
 */
export function phaseStates(current: StreamPhase | null, finished = false): PhaseStates {
  const at = current ? ORDER.indexOf(current) : -1;
  const result = {} as PhaseStates;
  ORDER.forEach((phase, index) => {
    if (finished || index < at) result[phase] = 'done';
    else if (index === at) result[phase] = 'active';
    else result[phase] = 'idle';
  });
  return result;
}

interface PhaseIndicatorProps {
  states: PhaseStates;
  className?: string;
}

/** Melchior, AT Field, Balthasar: three steps, each with its name and a written state. */
export function PhaseIndicator({ states, className }: PhaseIndicatorProps) {
  return (
    <ol className={cx(styles.list, className)} aria-label={t('phases.label')}>
      {ORDER.map((phase) => (
        <li
          key={phase}
          className={cx(styles.step, styles[states[phase]])}
          data-state={states[phase]}
        >
          <span className={styles.marker} aria-hidden="true" />
          <span className={styles.name}>{t(`phases.${phase}`)}</span>
          <span className={styles.state}>{t(`phases.${states[phase]}`)}</span>
        </li>
      ))}
    </ol>
  );
}
