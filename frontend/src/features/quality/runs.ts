import { useQuery } from '@tanstack/react-query';
import { queryKeys } from '../../api/keys';
import { evaluationApi, itemsOf } from '../../api/resources';
import type { EvalRun, Uuid } from '../../api/types';
import { runPhase } from './labels';

/** How often a run that is still going is asked for again. Tests shorten it. */
/** Runs listed on the page (the server pages the list). */
const RUNS_LIMIT = 100;

export const pollConfig = { ms: 2000 };

export function useRuns() {
  return useQuery({
    queryKey: queryKeys.evalRuns,
    queryFn: async ({ signal }) =>
      itemsOf(await evaluationApi.runs({ limit: RUNS_LIMIT }, { signal })),
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.some((run) => runPhase(run) === 'running') ? pollConfig.ms : false,
  });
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
