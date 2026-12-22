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
    http.get('/api/v1/providers', () => HttpResponse.json([makeProvider({ id: 'claude' })])),
    http.get('/api/v1/providers/:id/models', () =>
      HttpResponse.json([{ id: 'claude-test', display_name: 'Claude Test', context_window: 1 }]),
    ),
  );
  return { ...renderApp(route), bodies };
}

const startDialog = async (user: ReturnType<typeof open>['user']) => {
  await user.click(await screen.findByRole('button', { name: 'Nuova esecuzione' }));
  return within(await screen.findByRole('dialog', { name: 'Nuova esecuzione' }));
};

describe('answer runs', () => {
  it('cannot be chosen without a judge, and says why', async () => {
    const { user } = open('/stato/valutazione/esecuzioni', [older], null);
    const dialog = await startDialog(user);
    expect(dialog.getByRole('radio', { name: 'Risposte' })).toBeDisabled();
    expect(await dialog.findByText(/serve un giudice/)).toBeInTheDocument();
  });

  it('sends the mode, provider and model, and warns about the cost', async () => {
    const { user, bodies } = open('/stato/valutazione/esecuzioni', [older], JUDGE);
    const dialog = await startDialog(user);
    await waitFor(() => expect(dialog.getByRole('radio', { name: 'Risposte' })).toBeEnabled());
    await user.click(dialog.getByRole('radio', { name: 'Risposte' }));
    expect(dialog.getByText(/chiama due modelli/)).toBeInTheDocument();
    expect(dialog.getByText('Giudice: local · judge-model')).toBeInTheDocument();
    const start = dialog.getByRole('button', { name: 'Avvia' });
    await waitFor(() => expect(start).not.toHaveAttribute('aria-disabled', 'true'));
    await user.click(start);
    await waitFor(() =>
      expect(bodies).toEqual([{ mode: 'answer', provider_id: 'claude', model: 'claude-test' }]),
    );
  });

  it('writes a refusal of the server in Italian', async () => {
    const { user } = open('/stato/valutazione/esecuzioni', [older], JUDGE, 'judge_not_configured');
    const dialog = await startDialog(user);
    await user.click(dialog.getByRole('button', { name: 'Avvia' }));
    expect(await dialog.findByText(/Nessun giudice configurato/)).toBeInTheDocument();
  });

  it('shows the partial results of a run stopped by the budget', async () => {
    open(
      '/stato/valutazione/esecuzioni/r2',
      [run({ status: 'stopped_budget', error: 'budget_exceeded' })],
      JUDGE,
    );
    expect(await screen.findByText(/budget mensile è esaurito/)).toBeInTheDocument();
    expect(screen.getByText('Come si isola un host?')).toBeInTheDocument();
    expect(screen.getByText('Rerank attivo')).toBeInTheDocument();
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
    const { user } = open('/stato/valutazione/esecuzioni/r2', [run({ results })], JUDGE);
    const table = await screen.findByRole('table', { name: 'Risultati per caso' });
    expect(within(table).getByText('Giudizio parziale')).toBeInTheDocument();
    expect(within(table).getByText(/scritta solo con quelli consentiti/)).toBeInTheDocument();
    expect(within(table).getByText(/nessun voto assegnato/)).toBeInTheDocument();
    expect(within(table).getByText('Fermata dall’AT Field')).toBeInTheDocument();
    const row = within(table).getByText('Come si isola un host?').closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Mostra risposta' }));
    expect(within(row).getByText('<b>Scollega</b> il cavo.')).toBeInTheDocument();
    expect(within(row).getByText(/Manca un fatto/)).toBeInTheDocument();
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul risultato' });
    expect(within(menu).getByRole('menuitem', { name: 'Nascondi risposta' })).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Copia la risposta' })).toBeInTheDocument();
  });

  it('compares two picked runs with deltas, rerank on against off', async () => {
    const { user, router } = open('/stato/valutazione/esecuzioni', [run(), older], JUDGE);
    const button = await screen.findByRole('button', { name: 'Confronta (0 di 2)' });
    await user.click(
      await screen.findByRole('checkbox', { name: 'Seleziona Nuova per il confronto' }),
    );
    const row = screen.getByText('Base').closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(await screen.findByRole('menuitem', { name: 'Seleziona per il confronto' }));
    expect(button).toHaveTextContent('Confronta (2 di 2)');
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(
      await screen.findByRole('menuitem', { name: 'Confronta le selezionate' }),
    ).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(button);
    await waitFor(() => expect(router.state.location.search).toBe('?con=r1'));
    const table = await screen.findByRole('table', { name: 'Confronto con «Base»' });
    const faith = within(table).getByText('Fedeltà').closest('tr')!;
    expect(faith).toHaveTextContent('+20 pt');
    expect(screen.getByText(/Rerank spento/)).toBeInTheDocument();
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
      http.get('/api/v1/collections', () => HttpResponse.json([])),
    );
    const { user } = renderApp('/stato/valutazione');
    await user.click(await screen.findByRole('button', { name: 'Nuovo caso' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Nuovo caso di valutazione' }));
    await user.type(dialog.getByRole('textbox', { name: /^Domanda/ }), 'Fuori?');
    await user.click(dialog.getByRole('textbox', { name: 'Nuovo fatto' }));
    for (const fact of ['uno', 'due', 'tre']) {
      await user.keyboard(`${fact}{Enter}`);
    }
    await user.click(dialog.getByRole('button', { name: 'Sposta su tre' }));
    const list = dialog.getByRole('list', { name: 'Fatti attesi scelti' });
    await user.pointer({ keys: '[MouseRight]', target: within(list).getByText('uno') });
    await user.click(await screen.findByRole('menuitem', { name: 'Rimuovi' }));
    await user.type(dialog.getByRole('textbox', { name: 'Nuova frase' }), 'x{Enter}');
    await user.click(dialog.getByRole('button', { name: 'Salva' }));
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
  const NOTICE = 'Fatti attesi nascosti: un documento atteso non è più condiviso';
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
      http.get('/api/v1/collections', () => HttpResponse.json([])),
    );
    const { user } = renderApp('/stato/valutazione');
    const row = (await screen.findByText('Fuori?')).closest('tr')!;
    expect(within(row).getByText(NOTICE)).toBeInTheDocument();
    row.focus();
    await user.keyboard('{Enter}');
    const dialog = within(await screen.findByRole('dialog', { name: 'Modifica il caso' }));
    expect(dialog.getByText(NOTICE)).toBeInTheDocument();
    expect(dialog.queryByRole('textbox', { name: 'Nuovo fatto' })).not.toBeInTheDocument();
    return { user, dialog, bodies };
  }

  it('leaves the hidden fields out of the PATCH', async () => {
    const { user, dialog, bodies } = await editCase();
    await user.click(dialog.getByRole('button', { name: 'Salva' }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    for (const field of HIDDEN) expect(bodies[0]).not.toHaveProperty(field);
    expect(bodies[0]).toMatchObject({ question: 'Fuori?', expected_phrases: ['cavo'] });
  });

  it('sends them only after a confirmed replacement', async () => {
    const { user, dialog, bodies } = await editCase();
    await user.click(dialog.getByRole('button', { name: 'Sostituisci i fatti attesi' }));
    expect(dialog.getByText(/andrà perso/)).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Sostituisci' }));
    await user.type(dialog.getByRole('textbox', { name: 'Nuovo fatto' }), 'nuovo{Enter}');
    await user.click(dialog.getByRole('button', { name: 'Salva' }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      expected_facts: ['nuovo'],
      expected_answer_notes: '',
      expected_document_ids: [],
    });
  });
});
