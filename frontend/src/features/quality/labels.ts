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

export type RunPhase = 'running' | 'done' | 'failed' | 'stopped';

/** `pending` and `running` both mean the run is not over. */
export function runPhase(run: Pick<EvalRun, 'status'>): RunPhase {
  if (run.status === 'failed') return 'failed';
  if (run.status === 'done') return 'done';
  if (run.status === 'stopped_budget') return 'stopped';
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

const SHARE = new Intl.NumberFormat('it-IT', { style: 'percent', maximumFractionDigits: 1 });

/** A faithfulness or coverage score (0 to 1). */
export function formatShare(value: number | null | undefined): string {
  return typeof value === 'number' ? SHARE.format(value) : t('quality.common.notAvailable');
}

export const ANSWER_METRIC_KEYS = ['faithfulness', 'coverage'] as const;

export const JUDGE_STATUSES = ['judged', 'judge_partial', 'judge_skipped', 'judge_failed'] as const;
export const judgeStatusLabel = (status: string) =>
  known('quality.runs.judgeStatus', status, JUDGE_STATUSES);

const ANSWER_ERRORS = [
  'auth',
  'rate_limit',
  'unavailable',
  'bad_request',
  'unknown',
  'at_field',
  'empty',
] as const;
export const answerErrorLabel = (kind: string) =>
  known('quality.runs.answerErrors', kind, ANSWER_ERRORS);

export const modeLabel = (mode: string | undefined) =>
  known('quality.runs.modes', mode ?? 'retrieval', ['retrieval', 'answer']);

/** The rerank setting recorded with a run; null when the run does not say. */
export function rerankOf(
  settings: Record<string, unknown> | null | undefined,
): { enabled: boolean; model: string | null; fallbacks: number } | null {
  const raw = settings?.['rerank'];
  if (!raw || typeof raw !== 'object') return null;
  const value = raw as { enabled?: unknown; model?: unknown; fallbacks?: unknown };
  return {
    enabled: value.enabled === true,
    model: typeof value.model === 'string' ? value.model : null,
    fallbacks: typeof value.fallbacks === 'number' ? value.fallbacks : 0,
  };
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
