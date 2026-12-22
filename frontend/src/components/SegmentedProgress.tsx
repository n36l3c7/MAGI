import { t } from '../i18n';
import { cx } from './cx';
import styles from './SegmentedProgress.module.css';

export interface ProgressStep {
  id: string;
  /** The real name of the step. */
  label: string;
  state: 'pending' | 'active' | 'done' | 'error' | 'stopped';
  /** How far it got, for example "3/10". */
  detail?: string;
}

/** Segmented strip for long operations: one segment per real step, each with a written state. */
export function SegmentedProgress({
  label,
  steps,
  className,
  pulse = false,
}: {
  /** Accessible name of the operation. */
  label: string;
  steps: readonly ProgressStep[];
  className?: string;
  /** The active step also pulses: for work followed from outside. */
  pulse?: boolean;
}) {
  return (
    <ol className={cx(styles.list, pulse && styles.pulse, className)} aria-label={label}>
      {steps.map((step) => (
        <li
          key={step.id}
          className={cx(styles.step, styles[step.state])}
          data-state={step.state}
          aria-current={step.state === 'active' ? 'step' : undefined}
        >
          <span className={styles.segment} aria-hidden="true" />
          <span className={styles.name}>{step.label}</span>
          {step.detail ? <span className={styles.detail}>{step.detail}</span> : null}
          <span className={styles.state}>{t(`progress.${step.state}`)}</span>
        </li>
      ))}
    </ol>
  );
}
