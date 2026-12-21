import type { EvalRun, FeedbackReason, Grounding } from '../../api/types';
import { t, type StringKey } from '../../i18n';
import { PERMISSIONS } from '../../api/types';
import { paths } from '../../app/paths';

export const FEEDBACK_REASONS: readonly FeedbackReason[] = [
  'wrong_source',
  'missing_source',
  'invented',
  'incomplete',
  'other',
];

/** Written in Italian when known, as received otherwise (a newer server may add values). */
function known(prefix: string, value: string, keys: readonly string[]): string {
  return keys.includes(value) ? t(`${prefix}.${value}` as StringKey) : value;
}

export const reasonLabel = (reason: string) =>
  known('quality.feedback.reasons', reason, FEEDBACK_REASONS);

export const EVAL_KINDS = ['exact', 'semantic', 'entity', 'off_topic'] as const;
export const kindLabel = (kind: string) => known('quality.cases.kinds', kind, EVAL_KINDS);

export function groundingLabel(grounding: Grounding | null | undefined): string {
  return grounding ? t(`quality.grounding.${grounding}`) : t('quality.grounding.unknown');
}

export type RunPhase = 'running' | 'done' | 'failed';

/** `pending` and `running` both mean the run is not over. */
export function runPhase(run: Pick<EvalRun, 'status'>): RunPhase {
  if (run.status === 'failed') return 'failed';
  if (run.status === 'done') return 'done';
  return 'running';
}

export const runPhaseLabel = (phase: RunPhase) => t(`quality.runs.status.${phase}`);

const PERCENT = new Intl.NumberFormat('it-IT', { style: 'percent', maximumFractionDigits: 1 });
const DECIMAL = new Intl.NumberFormat('it-IT', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 3,
});

export type MetricKey = 'recall_at_5' | 'recall_at_10' | 'mrr' | 'off_topic_rejection';
export const METRIC_KEYS: readonly MetricKey[] = [
  'recall_at_5',
  'recall_at_10',
  'mrr',
  'off_topic_rejection',
];

/** Recall and rejection are shares (0 to 1) shown as percentages; MRR is a plain number. */
export function formatMetric(key: MetricKey, value: number | null | undefined): string {
  if (value === null || value === undefined) return t('quality.common.notAvailable');
  return key === 'mrr' ? DECIMAL.format(value) : PERCENT.format(value);
}

/** A signed difference between two metrics, written with a sign and never only a colour. */
export function formatDelta(key: MetricKey, delta: number): string {
  const sign = delta > 0 ? '+' : delta < 0 ? '−' : '±';
  const size = Math.abs(delta);
  const text =
    key === 'mrr'
      ? DECIMAL.format(size)
      : `${new Intl.NumberFormat('it-IT', { maximumFractionDigits: 1 }).format(size * 100)} pt`;
  return `${sign}${text}`;
}

export const evalPaths = {
  feedback: paths.statusFeedback,
  cases: paths.statusEvaluation,
  runs: `${paths.statusEvaluation}/esecuzioni`,
  run: (id: string, compareWith?: string) =>
    `${paths.statusEvaluation}/esecuzioni/${encodeURIComponent(id)}${
      compareWith ? `?con=${encodeURIComponent(compareWith)}` : ''
    }`,
} as const;

export { PERMISSIONS };
