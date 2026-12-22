import type { EvalRun, EvalStep } from '../../api/types';
import { SegmentedProgress, type ProgressStep } from '../../components';
import { t } from '../../i18n';

const STATE: Record<EvalStep['status'], ProgressStep['state']> = {
  pending: 'pending',
  running: 'active',
  done: 'done',
  failed: 'error',
  stopped: 'stopped',
};

/** The steps of a run with their counts; nothing for a run made before they were counted. */
export function RunProgress({ run }: { run: Pick<EvalRun, 'steps'> }) {
  if (!run.steps?.length) return null;
  return (
    <SegmentedProgress
      label={t('quality.runs.steps.label')}
      pulse
      steps={run.steps.map((step) => ({
        id: step.key,
        label: t(`quality.runs.steps.${step.key}`),
        state: STATE[step.status],
        detail: `${step.done}/${step.total}`,
      }))}
    />
  );
}
