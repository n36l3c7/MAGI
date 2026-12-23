import { t } from '../i18n';
import type { StreamPhase } from '../api/types';
import { AtFieldEmblem } from './AtFieldEmblem';
import styles from './PhaseIndicator.module.css';
import { cx } from './cx';

export type PhaseState = 'idle' | 'active' | 'done';
export type PhaseStates = Record<Exclude<StreamPhase, 'tools'>, PhaseState> & {
  tools?: PhaseState;
};

/** The tool node appears between AT Field and Balthasar only once a run used a tool. */
const ORDER: readonly StreamPhase[] = ['melchior', 'at_field', 'tools', 'balthasar'];

/**
 * Maps the streaming progress to the state of each step. `current` is the last phase
 * event received (null before the first one); `finished` marks the end of the stream.
 */
export function phaseStates(
  current: StreamPhase | null,
  finished = false,
  usedTools = current === 'tools',
): PhaseStates {
  const order = usedTools ? ORDER : ORDER.filter((phase) => phase !== 'tools');
  const at = current ? order.indexOf(current) : -1;
  const result = {} as PhaseStates;
  order.forEach((phase, index) => {
    if (finished || index < at) result[phase] = 'done';
    else if (index === at) result[phase] = 'active';
    else result[phase] = 'idle';
  });
  return result;
}

interface PhaseIndicatorProps {
  states: PhaseStates;
  className?: string;
  /** A real figure per node: exclusions, the model name. Absent means unknown. */
  figures?: Partial<Record<StreamPhase, string>>;
  /** Collections the AT Field kept out: the emblem rises in the middle node. */
  excluded?: number;
  /** The answer ended badly: the node that was working says so. */
  outcome?: 'error' | 'stopped';
  /** Elapsed time, already formatted. */
  elapsed?: string;
}

const HEX = '22,2 40,12 40,32 22,42 4,32 4,12';

/** Melchior, AT Field, (tools,) Balthasar: linked hexagon nodes, each with a written state. */
export function PhaseIndicator({
  states,
  className,
  figures,
  excluded = 0,
  outcome,
  elapsed,
}: PhaseIndicatorProps) {
  return (
    <div className={cx(styles.wrap, className)}>
      <ol className={styles.list} aria-label={t('phases.label')}>
        {ORDER.filter((phase) => states[phase] !== undefined).map((phase) => {
          const own = states[phase] ?? 'idle';
          const state = outcome && own === 'active' ? outcome : own;
          const raised = phase === 'at_field' && excluded > 0;
          return (
            <li key={phase} className={cx(styles.step, styles[state])} data-state={state}>
              <span className={styles.node} aria-hidden="true">
                <svg width="44" height="44" viewBox="0 0 44 44" focusable="false">
                  <polygon className={styles.rim} points={HEX} />
                  {state === 'done' && !raised ? (
                    <path className={styles.tick} d="M14 22l6 6 11-12" />
                  ) : null}
                  {state === 'error' || state === 'stopped' ? (
                    <path className={styles.cross} d="M15 15l14 14M29 15L15 29" />
                  ) : null}
                </svg>
                {raised ? (
                  <AtFieldEmblem
                    size={24}
                    rings={excluded}
                    state="raised"
                    className={styles.emblem}
                  />
                ) : null}
              </span>
              <span className={styles.name}>
                {phase === 'tools' ? t('tools.phase') : t(`phases.${phase}`)}
              </span>
              <span className={styles.state}>{t(`phases.${state}`)}</span>
              {figures?.[phase] ? <span className={styles.figure}>{figures[phase]}</span> : null}
            </li>
          );
        })}
      </ol>
      {elapsed ? <span className={styles.elapsed}>{elapsed}</span> : null}
    </div>
  );
}
