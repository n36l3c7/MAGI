import { listing } from '../../test/listing';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { EvalJudge, EvalResult, EvalRun } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const MANAGER = ['sessions.use', 'documents.read_shared', 'evaluation.read', 'evaluation.manage'];
const JUDGE: EvalJudge = { provider_id: 'local', model: 'judge-model' };

const answered = (overrides: Partial<EvalResult> = {}): EvalResult => ({
  case_id: 'c1',
  question: 'Come si isola un host?',
  kind: 'semantic',
  hit_rank: 1,
  passed: true,
  retrieved: [],
  answer: '<b>Scollega</b> il cavo.',
  answer_withheld: false,
  answer_error: null,
  judge_status: 'judged',
  faithfulness: 0.9,
  faithfulness_reason: 'Tutto citato',
  coverage: 0.5,
  coverage_reason: 'Manca un fatto',
  ...overrides,
});

const run = (overrides: Partial<EvalRun> = {}): EvalRun => ({
  id: 'r2',
  label: 'Nuova',
  status: 'done',
  mode: 'answer',
  model: 'claude-test',
  judge_provider: 'local',
  judge_model: 'judge-model',
  started_at: '2026-12-22T10:00:00Z',
  finished_at: '2026-12-22T10:05:00Z',
  settings: { rerank: { enabled: true, model: 'reranker-x', top_n: 30, fallbacks: 0 } },
  metrics: {
    overall: { recall_at_5: 0.9, cases: 1 },
    answer: {
      faithfulness: 0.9,
      coverage: 0.5,
      judged: 1,
      judge_partial: 0,
      judge_skipped: 0,
      judge_failed: 0,
      answer_errors: 0,
    },
  },
  results: [answered()],
  ...overrides,
});

const older = run({
  id: 'r1',
  label: 'Base',
  started_at: '2026-12-21T10:00:00Z',
  settings: { rerank: { enabled: false, model: null, top_n: null } },
  metrics: {
    overall: { recall_at_5: 0.8, cases: 1 },
    answer: {
      faithfulness: 0.7,
      coverage: 0.5,
      judged: 1,
      judge_partial: 0,
      judge_skipped: 0,
      judge_failed: 0,
      answer_errors: 0,
    },
  },
});

function open(route: string, runs: EvalRun[], judge: EvalJudge | null, refuse?: string) {
  const bodies: unknown[] = [];
  mockAuthServer(makeMe({ permissions: MANAGER }));
  server.use(
    http.get('/api/v1/evaluation/runs', () =>
      HttpResponse.json({ items: runs, total: runs.length, judge }),
    ),
    http.get('/api/v1/evaluation/runs/:id', ({ params }) =>
      HttpResponse.json(runs.find((r) => r.id === params['id'])),
    ),
    http.post('/api/v1/evaluation/runs', async ({ request }) => {
      bodies.push(await request.json());
      return refuse
        ? HttpResponse.json(errorBody(refuse), { status: 409 })
        : HttpResponse.json(run({ id: 'r2' }), { status: 202 });
    }),
    http.get('/api/v1/providers', () =>
      HttpResponse.json(listing([makeProvider({ id: 'claude' })])),
    ),
    http.get('/api/v1/providers/:id/models', () =>
      HttpResponse.json(
        listing([{ id: 'claude-test', display_name: 'Claude Test', context_window: 1 }]),
      ),
    ),
  );
  return { ...renderApp(route), bodies };
}

const startDialog = async (user: ReturnType<typeof open>['user']) => {
  await user.click(await screen.findByRole('button', { name: 'New run' }));
  return within(await screen.findByRole('dialog', { name: 'New run' }));
};

describe('answer runs', () => {
  it('cannot be chosen without a judge, and says why', async () => {
    const { user } = open('/status/evaluation/runs', [older], null);
    const dialog = await startDialog(user);
    expect(dialog.getByRole('radio', { name: 'Answers' })).toBeDisabled();
    expect(await dialog.findByText(/needs a judge/)).toBeInTheDocument();
  });

  it('sends the mode, provider and model, and warns about the cost', async () => {
    const { user, bodies } = open('/status/evaluation/runs', [older], JUDGE);
    const dialog = await startDialog(user);
    await waitFor(() => expect(dialog.getByRole('radio', { name: 'Answers' })).toBeEnabled());
    await user.click(dialog.getByRole('radio', { name: 'Answers' }));
    expect(dialog.getByText(/calls two models/)).toBeInTheDocument();
    expect(dialog.getByText('Judge: local · judge-model')).toBeInTheDocument();
    const start = dialog.getByRole('button', { name: 'Start' });
    await waitFor(() => expect(start).not.toHaveAttribute('aria-disabled', 'true'));
    await user.click(start);
    await waitFor(() =>
      expect(bodies).toEqual([{ mode: 'answer', provider_id: 'claude', model: 'claude-test' }]),
    );
  });

  it('writes a refusal of the server in Italian', async () => {
    const { user } = open('/status/evaluation/runs', [older], JUDGE, 'judge_not_configured');
    const dialog = await startDialog(user);
    await user.click(dialog.getByRole('button', { name: 'Start' }));
    expect(await dialog.findByText(/No judge configured/)).toBeInTheDocument();
  });

  it('shows the partial results of a run stopped by the budget', async () => {
    open(
      '/status/evaluation/runs/r2',
      [run({ status: 'stopped_budget', error: 'budget_exceeded' })],
      JUDGE,
    );
    expect(await screen.findByText(/monthly budget is used up/)).toBeInTheDocument();
    expect(screen.getByText('Come si isola un host?')).toBeInTheDocument();
    expect(screen.getByText('Rerank on')).toBeInTheDocument();
  });

  it('writes the judge statuses and answer errors, and shows the answer as plain text', async () => {
    const results = [
      answered({ judge_status: 'judge_partial' }),
      answered({ case_id: 'c2', question: 'Due', judge_status: 'judge_skipped', answer: null }),
      answered({
        case_id: 'c3',
        question: 'Tre',
        judge_status: null,
        answer: null,
        answer_error: 'at_field',
        faithfulness: null,
        coverage: null,
        faithfulness_reason: null,
        coverage_reason: null,
      }),
    ];
    const { user } = open('/status/evaluation/runs/r2', [run({ results })], JUDGE);
    const table = await screen.findByRole('table', { name: 'Results by case' });
    expect(within(table).getByText('Partial judgement')).toBeInTheDocument();
    expect(within(table).getByText(/written only with those allowed/)).toBeInTheDocument();
    expect(within(table).getByText(/no score given/)).toBeInTheDocument();
    expect(within(table).getByText('Stopped by the AT Field')).toBeInTheDocument();
    const row = within(table).getByText('Come si isola un host?').closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Show answer' }));
    expect(within(row).getByText('<b>Scollega</b> il cavo.')).toBeInTheDocument();
    expect(within(row).getByText(/Manca un fatto/)).toBeInTheDocument();
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Result actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Hide answer' })).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Copy answer' })).toBeInTheDocument();
  });

  it('compares two picked runs with deltas, rerank on against off', async () => {
    const { user, router } = open('/status/evaluation/runs', [run(), older], JUDGE);
    const button = await screen.findByRole('button', { name: 'Compare (0 of 2)' });
    await user.click(await screen.findByRole('checkbox', { name: 'Select Nuova for comparison' }));
    const row = screen.getByText('Base').closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(await screen.findByRole('menuitem', { name: 'Select for comparison' }));
    expect(button).toHaveTextContent('Compare (2 of 2)');
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(await screen.findByRole('menuitem', { name: 'Compare selected' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(button);
    await waitFor(() => expect(router.state.location.search).toBe('?compare=r1'));
    const table = await screen.findByRole('table', { name: 'Comparison with “Base”' });
    const faith = within(table).getByText('Faithfulness').closest('tr')!;
    expect(faith).toHaveTextContent('+20 pt');
    expect(screen.getByText(/Rerank off/)).toBeInTheDocument();
  });
});

describe('expected facts', () => {
  it('are added, reordered and removed, also from the context menu', async () => {
    const bodies: unknown[] = [];
    mockAuthServer(makeMe({ permissions: MANAGER }));
    server.use(
      http.get('/api/v1/evaluation/cases', () => HttpResponse.json([])),
      http.post('/api/v1/evaluation/cases', async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json({ id: 'c9' }, { status: 201 });
      }),
      http.get('/api/v1/collections', () => HttpResponse.json(listing([]))),
    );
    const { user } = renderApp('/status/evaluation');
    await user.click(await screen.findByRole('button', { name: 'New case' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    await user.type(dialog.getByRole('textbox', { name: /^Question/ }), 'Fuori?');
    await user.click(dialog.getByRole('textbox', { name: 'New fact' }));
    for (const fact of ['uno', 'due', 'tre']) {
      await user.keyboard(`${fact}{Enter}`);
    }
    await user.click(dialog.getByRole('button', { name: 'Move up tre' }));
    const list = dialog.getByRole('list', { name: 'Chosen expected facts' });
    await user.pointer({ keys: '[MouseRight]', target: within(list).getByText('uno') });
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }));
    await user.type(dialog.getByRole('textbox', { name: 'New phrase' }), 'x{Enter}');
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({ expected_facts: ['tre', 'due'] });
  });
});

describe('withheld expected facts', () => {
  const hiddenCase = {
    id: 'c1',
    question: 'Fuori?',
    kind: 'semantic',
    collection_ids: [],
    expected_document_ids: [],
    expected_phrases: ['cavo'],
    notes: '',
    enabled: true,
    expected_facts: [],
    expected_answer_notes: '',
    facts_withheld: true,
  };
  const NOTICE = 'Expected facts hidden: an expected document is no longer shared';
  const HIDDEN = ['expected_facts', 'expected_answer_notes', 'expected_document_ids'];

  async function editCase() {
    const bodies: Record<string, unknown>[] = [];
    mockAuthServer(makeMe({ permissions: MANAGER }));
    server.use(
      http.get('/api/v1/evaluation/cases', () =>
        HttpResponse.json({ items: [hiddenCase], total: 1 }),
      ),
      http.patch('/api/v1/evaluation/cases/c1', async ({ request }) => {
        bodies.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json(hiddenCase);
      }),
      http.get('/api/v1/collections', () => HttpResponse.json(listing([]))),
    );
    const { user } = renderApp('/status/evaluation');
    const row = (await screen.findByText('Fuori?')).closest('tr')!;
    expect(within(row).getByText(NOTICE)).toBeInTheDocument();
    row.focus();
    await user.keyboard('{Enter}');
    const dialog = within(await screen.findByRole('dialog', { name: 'Edit case' }));
    expect(dialog.getByText(NOTICE)).toBeInTheDocument();
    expect(dialog.queryByRole('textbox', { name: 'New fact' })).not.toBeInTheDocument();
    return { user, dialog, bodies };
  }

  it('leaves the hidden fields out of the PATCH', async () => {
    const { user, dialog, bodies } = await editCase();
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    for (const field of HIDDEN) expect(bodies[0]).not.toHaveProperty(field);
    expect(bodies[0]).toMatchObject({ question: 'Fuori?', expected_phrases: ['cavo'] });
  });

  it('sends them only after a confirmed replacement', async () => {
    const { user, dialog, bodies } = await editCase();
    await user.click(dialog.getByRole('button', { name: 'Replace expected facts' }));
    expect(dialog.getByText(/will be lost/)).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Replace' }));
    await user.type(dialog.getByRole('textbox', { name: 'New fact' }), 'nuovo{Enter}');
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      expected_facts: ['nuovo'],
      expected_answer_notes: '',
      expected_document_ids: [],
    });
  });
});
