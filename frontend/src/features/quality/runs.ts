import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { evaluationApi, itemsOf } from '../../api/resources';
import type { EvalJudge, EvalRun, EvalRunList, Uuid } from '../../api/types';
import { runPhase } from './labels';

/** How often a run that is still going is asked for again. Tests shorten it. */
/** Runs listed on the page (the server pages the list). */
const RUNS_LIMIT = 100;

export const pollConfig = { ms: 2000 };

function useRunList<T>(select: (body: EvalRunList | EvalRun[]) => T) {
  return useQuery({
    queryKey: queryKeys.evalRuns,
    queryFn: ({ signal }): Promise<EvalRunList | EvalRun[]> =>
      evaluationApi.runs({ limit: RUNS_LIMIT }, { signal }),
    select,
    retry: false,
    refetchInterval: (query) =>
      itemsOf(query.state.data).some((run) => runPhase(run) === 'running') ? pollConfig.ms : false,
  });
}

export function useRuns() {
  return useRunList(itemsOf<EvalRun>);
}

const judgeOf = (body: EvalRunList | EvalRun[]): EvalJudge | null =>
  Array.isArray(body) ? null : (body.judge ?? null);

/** The configured judge (null: answer runs are not available). */
export function useJudge() {
  return useRunList(judgeOf);
}

export function useRun(id: Uuid | null) {
  return useQuery({
    queryKey: queryKeys.evalRun(id ?? ''),
    queryFn: ({ signal }) => evaluationApi.run(id ?? '', { signal }),
    enabled: id !== null,
    retry: false,
    refetchInterval: (query) =>
      query.state.data && runPhase(query.state.data) === 'running' ? pollConfig.ms : false,
  });
}

/** A run's name: its label, or the date it started. */
export function runName(run: Pick<EvalRun, 'label' | 'id'>, fallback: string): string {
  return run.label?.trim() || fallback;
}
