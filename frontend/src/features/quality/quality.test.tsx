import { listing } from '../../test/listing';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { EvalCase, EvalRun, FeedbackItem } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';
import { pollConfig } from './runs';

const MEMBER = ['sessions.use'];
const REVIEWER = [...MEMBER, 'documents.read_shared', 'feedback.read', 'evaluation.read'];
const MANAGER = [...REVIEWER, 'evaluation.manage'];

const item = (overrides: Partial<FeedbackItem> = {}): FeedbackItem => ({
  id: 'f1',
  rating: 'down',
  reasons: ['wrong_source', 'invented'],
  note: 'Citata la procedura sbagliata',
  created_at: '2026-12-20T10:00:00Z',
  author_name: 'Bruno Verdi',
  session_id: 's9',
  session_title: 'Triage del beacon',
  message_id: 'm9',
  question_excerpt: 'Come isolo l’host?',
  provider: 'claude',
  model: 'claude-test',
  grounding: 'partial',
  ...overrides,
});

const evalCase = (overrides: Partial<EvalCase> = {}): EvalCase => ({
  id: 'c1',
  question: 'Come si isola un host infetto?',
  kind: 'semantic',
  collection_ids: [],
  expected_document_ids: ['d1', 'd2'],
  expected_phrases: ['isolare'],
  notes: '',
  enabled: true,
  ...overrides,
});

const run = (overrides: Partial<EvalRun> = {}): EvalRun => ({
  id: 'r1',
  label: 'Base',
  status: 'done',
  started_at: '2026-12-20T10:00:00Z',
  finished_at: '2026-12-20T10:01:00Z',
  started_by: 'Alice Rossi',
  settings: { top_k: 8 },
  metrics: {
    overall: { recall_at_5: 0.8, recall_at_10: 0.9, mrr: 0.55, off_topic_rejection: 1, cases: 3 },
    by_kind: { exact: { recall_at_5: 1, mrr: 1 }, semantic: { recall_at_5: 0.6, mrr: 0.4 } },
  },
  results: [
    {
      case_id: 'c1',
      question: 'Come si isola un host infetto?',
      kind: 'semantic',
      hit_rank: 2,
      passed: true,
      retrieved: [
        { document_id: 'd1', title: 'Runbook ransomware', score: 0.83, reason: 'semantic' },
      ],
    },
    {
      case_id: 'c2',
      question: 'CVE-2024-1234',
      kind: 'exact',
      hit_rank: null,
      passed: false,
      retrieved: [],
    },
  ],
  ...overrides,
});

const running = (id: string, label: string): EvalRun =>
  run({ id, label, status: 'running', finished_at: null, metrics: null, results: null });

interface Calls {
  list: string[];
  caseBodies: { method: string; id: string; body: unknown }[];
  fromFeedback: unknown[];
  runBodies: unknown[];
  exports: number;
  imports: string[];
}

interface Data {
  feedback?: FeedbackItem[];
  cases?: EvalCase[];
  runs?: EvalRun[];
  runDetail?: (id: string) => EvalRun | undefined;
}

function mockQuality(data: Data = {}) {
  const calls: Calls = {
    list: [],
    caseBodies: [],
    fromFeedback: [],
    runBodies: [],
    exports: 0,
    imports: [],
  };
  const cases = data.cases ?? [
    evalCase(),
    evalCase({
      id: 'c2',
      question: 'CVE-2024-1234',
      kind: 'exact',
      expected_document_ids: ['d1'],
      enabled: false,
    }),
  ];
  const runs = data.runs ?? [run()];
  server.use(
    http.get('/api/v1/feedback', ({ request }) => {
      calls.list.push(new URL(request.url).search);
      const items = data.feedback ?? [item()];
      return HttpResponse.json({ items, total: items.length });
    }),
    http.get('/api/v1/feedback/summary', () =>
      HttpResponse.json(
        listing([
          { provider: 'claude', model: 'claude-test', up: 7, down: 2 },
          { provider: 'local', model: 'llama', up: 1, down: 4 },
        ]),
      ),
    ),
    http.post('/api/v1/evaluation/cases/from-feedback', async ({ request }) => {
      calls.fromFeedback.push(await request.json());
      return HttpResponse.json({
        question: 'Come isolo l’host?',
        kind: 'semantic',
        expected_document_ids: ['d1'],
        expected_phrases: [],
      });
    }),
    http.get('/api/v1/evaluation/cases/export', () => {
      calls.exports += 1;
      return new HttpResponse('cases:\n  - question: x\n', {
        headers: { 'Content-Type': 'application/yaml' },
      });
    }),
    http.post('/api/v1/evaluation/cases/import', async ({ request }) => {
      calls.imports.push(await request.text());
      return HttpResponse.json({ imported: 4 });
    }),
    http.get('/api/v1/evaluation/cases', () => HttpResponse.json(cases)),
    http.post('/api/v1/evaluation/cases', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      calls.caseBodies.push({ method: 'POST', id: '', body });
      return HttpResponse.json({ id: 'new', ...body }, { status: 201 });
    }),
    http.patch('/api/v1/evaluation/cases/:id', async ({ request, params }) => {
      const body = (await request.json()) as Record<string, unknown>;
      calls.caseBodies.push({ method: 'PATCH', id: String(params['id']), body });
      return HttpResponse.json({ ...cases[0], ...body });
    }),
    http.delete('/api/v1/evaluation/cases/:id', ({ params }) => {
      calls.caseBodies.push({ method: 'DELETE', id: String(params['id']), body: null });
      return new HttpResponse(null, { status: 204 });
    }),
    http.get('/api/v1/evaluation/runs', () => HttpResponse.json(runs)),
    http.post('/api/v1/evaluation/runs', async ({ request }) => {
      calls.runBodies.push(await request.json());
      return HttpResponse.json(running('r9', 'Nuova'), { status: 202 });
    }),
    http.get('/api/v1/evaluation/runs/:id', ({ params }) => {
      const id = String(params['id']);
      const found = data.runDetail?.(id) ?? runs.find((r) => r.id === id);
      return found
        ? HttpResponse.json(found)
        : HttpResponse.json(errorBody('not_found'), { status: 404 });
    }),
    http.get('/api/v1/providers', () =>
      HttpResponse.json(
        listing([makeProvider(), makeProvider({ id: 'local', display_name: 'Local' })]),
      ),
    ),
    http.get('/api/v1/collections', () =>
      HttpResponse.json(
        listing([
          {
            id: 'col1',
            name: 'Procedure',
            description: '',
            allowed_providers: ['claude'],
            document_count: 1,
            archived_at: null,
            created_at: '2026-01-01T00:00:00Z',
            updated_at: '2026-01-01T00:00:00Z',
          },
        ]),
      ),
    ),
    http.get('/api/v1/documents/:id', ({ params }) =>
      HttpResponse.json({ id: params['id'], title: `Documento ${String(params['id'])}` }),
    ),
    http.get('/api/v1/documents', ({ request }) => {
      calls.list.push(`documents${new URL(request.url).search}`);
      return HttpResponse.json({
        items: [{ id: 'd3', title: 'Guida VPN' }],
        total: 1,
        limit: 8,
        offset: 0,
      });
    }),
  );
  return calls;
}

function open(route: string, permissions: string[], data?: Data) {
  mockAuthServer(makeMe({ permissions }));
  const calls = mockQuality(data);
  return { ...renderApp(route), calls };
}

const labelsOf = (menu: HTMLElement) =>
  within(menu)
    .getAllByRole('menuitem')
    .map((i) => i.firstElementChild?.textContent);

const tabNames = (list: HTMLElement) =>
  within(list)
    .getAllByRole('tab')
    .map((tab) => tab.textContent);

describe('feedback search', () => {
  it('is done by the server', async () => {
    const { user, calls } = open('/status/feedback', ['feedback.read']);
    await user.type(await screen.findByRole('searchbox', { name: 'Search the feedback' }), 'vpn');
    await waitFor(() => expect(calls.list.some((q) => q.includes('q=vpn'))).toBe(true));
  });
});

describe('Stato tabs', () => {
  it('shows no tabs to a plain member, and keeps the console button', async () => {
    open('/status', MEMBER);
    expect(await screen.findByRole('link', { name: 'Console view' })).toBeInTheDocument();
    expect(screen.queryByRole('tablist', { name: 'Status sections' })).toBeNull();
  });

  it('shows only the tabs the role may use', async () => {
    const { unmount } = open('/status', [...MEMBER, 'feedback.read']);
    expect(tabNames(await screen.findByRole('tablist', { name: 'Status sections' }))).toEqual([
      'Status',
      'Feedback',
    ]);
    unmount();
    open('/status', REVIEWER);
    expect(tabNames(await screen.findByRole('tablist', { name: 'Status sections' }))).toEqual([
      'Status',
      'Feedback',
      'Evaluation',
    ]);
    expect(screen.getByRole('link', { name: 'Console view' })).toBeInTheDocument();
  });

  it('hides Valutazione without documents.read_shared, which the server also requires', async () => {
    open('/status', ['sessions.use', 'feedback.read', 'evaluation.read']);
    expect(tabNames(await screen.findByRole('tablist', { name: 'Status sections' }))).toEqual([
      'Status',
      'Feedback',
    ]);
  });

  it('moves between tabs through the routes', async () => {
    const { user, router } = open('/status', REVIEWER);
    await user.click(await screen.findByRole('tab', { name: 'Feedback' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/feedback'));
    expect(await screen.findByRole('table', { name: 'Feedback on answers' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Console view' })).toBeNull();
    await user.click(screen.getByRole('tab', { name: 'Evaluation' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/evaluation'));
  });

  it('keeps the same header on every tab', async () => {
    const { user } = open('/status', REVIEWER);
    const header = 'Module health and instance management';
    expect(await screen.findByText(header)).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Feedback' }));
    await screen.findByRole('table', { name: 'Feedback on answers' });
    expect(screen.getByText(header)).toBeInTheDocument();
  });

  it('refuses the routes without the permission', async () => {
    open('/status/feedback', MEMBER);
    expect(await screen.findAllByText('Access not allowed')).not.toHaveLength(0);
    expect(screen.queryByRole('table', { name: 'Feedback on answers' })).toBeNull();
  });

  it('adds Riscontri and Valutazione to the palette only when permitted', async () => {
    const first = open('/status', MEMBER);
    await screen.findByRole('link', { name: 'Console view' });
    await first.user.keyboard('{Control>}k{/Control}');
    await screen.findByRole('dialog');
    expect(screen.queryByRole('option', { name: /Feedback/ })).toBeNull();
    first.unmount();
    const second = open('/status', REVIEWER);
    await screen.findByRole('tablist', { name: 'Status sections' });
    await second.user.keyboard('{Control>}k{/Control}');
    expect(await screen.findByRole('option', { name: /Feedback/ })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: /Evaluation/ })).toBeInTheDocument();
  });
});

describe('Feedback', () => {
  it('shows counts per model and the list, with the session linked to the message', async () => {
    open('/status/feedback', REVIEWER);
    const card = (await screen.findByRole('heading', { name: 'claude · claude-test' })).closest(
      'section',
    )!;
    expect(within(card).getByText('7')).toBeInTheDocument();
    expect(within(card).getByText('2')).toBeInTheDocument();
    const table = await screen.findByRole('table', { name: 'Feedback on answers' });
    const row = within(table).getByText('Bruno Verdi').closest('tr')!;
    expect(within(row).getByText('Not helpful')).toBeInTheDocument();
    expect(within(row).getByText('Wrong source, Made up')).toBeInTheDocument();
    expect(within(row).getByText('Partly sourced')).toBeInTheDocument();
    expect(within(row).getByRole('link', { name: 'Triage del beacon' })).toHaveAttribute(
      'href',
      '/sessions/s9#message-m9',
    );
  });

  it('sends the filters to the server', async () => {
    const { user, calls } = open('/status/feedback', REVIEWER);
    await screen.findByRole('table', { name: 'Feedback on answers' });
    await user.click(screen.getByRole('button', { name: /^Filters/ }));
    await chooseOption(user, screen.getByRole('combobox', { name: 'Rating' }), 'down');
    await chooseOption(user, screen.getByRole('combobox', { name: 'Reason' }), 'invented');
    await chooseOption(user, screen.getByRole('combobox', { name: 'Provider' }), 'local');
    await waitFor(() => {
      const last = new URLSearchParams(calls.list.filter((s) => s.startsWith('?')).at(-1));
      expect(last.get('rating')).toBe('down');
      expect(last.get('reason')).toBe('invented');
      expect(last.get('provider')).toBe('local');
    });
    expect(await screen.findByText(/Rating: Not helpful/)).toBeInTheDocument();
  });

  it('says why an answer about an incident cannot become a case', async () => {
    const { user } = open('/status/feedback', MANAGER);
    server.use(
      http.post('/api/v1/evaluation/cases/from-feedback', () =>
        HttpResponse.json({ detail: { code: 'incident_session', message: 'x' } }, { status: 409 }),
      ),
    );
    const table = await screen.findByRole('table', { name: 'Feedback on answers' });
    const row = within(table).getByText('Bruno Verdi').closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(
      within(await screen.findByRole('menu')).getByRole('menuitem', {
        name: 'Create an evaluation case',
      }),
    );
    expect(await screen.findByText(/incident session/)).toBeInTheDocument();
  });

  it('creates an evaluation case from a row, for those who manage the evaluation', async () => {
    const { user, calls } = open('/status/feedback', MANAGER);
    const table = await screen.findByRole('table', { name: 'Feedback on answers' });
    const row = within(table).getByText('Bruno Verdi').closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Feedback actions' });
    expect(labelsOf(menu)).toEqual(['Open session', 'Create an evaluation case', 'Copy note']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Create an evaluation case' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    await waitFor(() => expect(calls.fromFeedback).toEqual([{ feedback_id: 'f1' }]));
    expect(dialog.getByRole('textbox', { name: /^Question/ })).toHaveValue('Come isolo l’host?');
    expect(await dialog.findByText('Documento d1')).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.caseBodies[0]?.method).toBe('POST'));
    expect(calls.caseBodies[0]?.body).toMatchObject({
      question: 'Come isolo l’host?',
      expected_document_ids: ['d1'],
      enabled: true,
    });
  });

  it('does not offer "Crea un caso" without evaluation.manage, and opens by Shift+F10', async () => {
    const { user } = open('/status/feedback', REVIEWER);
    const table = await screen.findByRole('table', { name: 'Feedback on answers' });
    const row = within(table).getByText('Bruno Verdi').closest('tr')!;
    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    const menu = await screen.findByRole('menu', { name: 'Feedback actions' });
    expect(labelsOf(menu)).toEqual(['Open session', 'Copy note']);
  });

  it('copies the note', async () => {
    const { user } = open('/status/feedback', REVIEWER);
    const table = await screen.findByRole('table', { name: 'Feedback on answers' });
    await user.pointer({
      keys: '[MouseRight]',
      target: within(table).getByText('Bruno Verdi').closest('tr')!,
    });
    await user.click(await screen.findByRole('menuitem', { name: 'Copy note' }));
    expect(await screen.findByText('Note copied')).toBeInTheDocument();
    expect(await navigator.clipboard.readText()).toBe('Citata la procedura sbagliata');
  });
});

describe('Valutazione: casi', () => {
  it('lists the cases with kind, expected documents and state', async () => {
    open('/status/evaluation', REVIEWER);
    const table = await screen.findByRole('table', { name: 'Evaluation cases' });
    const first = within(table).getByText('Come si isola un host infetto?').closest('tr')!;
    expect(within(first).getByText('Semantic')).toBeInTheDocument();
    expect(within(first).getByText('2')).toBeInTheDocument();
    expect(within(first).getByText('Enabled')).toBeInTheDocument();
    expect(within(table).getByText('Disabled')).toBeInTheDocument();
    // Read only: no way to create or import.
    expect(screen.queryByRole('button', { name: 'New case' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Import YAML' })).toBeNull();
  });

  it('creates a case choosing a shared document through the search', async () => {
    const { user, calls } = open('/status/evaluation', MANAGER);
    await user.click(await screen.findByRole('button', { name: 'New case' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    expect(dialog.getByRole('button', { name: 'Save' })).toHaveAttribute('aria-disabled', 'true');
    await user.type(dialog.getByRole('textbox', { name: /^Question/ }), 'Chi usa la VPN?');
    await chooseOption(user, dialog.getByRole('combobox', { name: 'Case type' }), 'entity');
    await user.click(dialog.getByRole('checkbox', { name: 'Procedure' }));
    await user.type(dialog.getByRole('searchbox', { name: 'Search for a shared document' }), 'vpn');
    await user.click(await dialog.findByRole('button', { name: 'Add Guida VPN' }));
    expect(calls.list.some((s) => s.startsWith('documents') && s.includes('scope=shared'))).toBe(
      true,
    );
    await user.type(dialog.getByRole('textbox', { name: 'New phrase' }), 'accesso remoto{Enter}');
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.caseBodies).toHaveLength(1));
    expect(calls.caseBodies[0]?.body).toEqual({
      question: 'Chi usa la VPN?',
      kind: 'entity',
      collection_ids: ['col1'],
      expected_document_ids: ['d3'],
      expected_phrases: ['accesso remoto'],
      notes: '',
      enabled: true,
      expected_facts: [],
      expected_answer_notes: '',
    });
  });

  it('edits, duplicates, disables and deletes from the row menu', async () => {
    const { user, calls } = open('/status/evaluation', MANAGER);
    const rowOf = async () =>
      (await screen.findByText('Come si isola un host infetto?')).closest('tr')!;

    await user.pointer({ keys: '[MouseRight]', target: await rowOf() });
    let menu = await screen.findByRole('menu', { name: 'Case actions' });
    expect(labelsOf(menu)).toEqual(['Edit', 'Duplicate', 'Disable', 'Copy question', 'Delete']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Edit' }));
    let dialog = within(await screen.findByRole('dialog', { name: 'Edit case' }));
    const field = dialog.getByRole('textbox', { name: /^Question/ });
    await user.clear(field);
    await user.type(field, 'Nuova domanda');
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.caseBodies.at(-1)?.method).toBe('PATCH'));
    expect(calls.caseBodies.at(-1)).toMatchObject({
      id: 'c1',
      body: { question: 'Nuova domanda' },
    });

    await user.pointer({ keys: '[MouseRight]', target: await rowOf() });
    menu = await screen.findByRole('menu', { name: 'Case actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Duplicate' }));
    dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    expect(dialog.getByRole('textbox', { name: /^Question/ })).toHaveValue(
      'Come si isola un host infetto?',
    );
    await user.click(dialog.getByRole('button', { name: 'Cancel' }));

    await user.pointer({ keys: '[MouseRight]', target: await rowOf() });
    menu = await screen.findByRole('menu', { name: 'Case actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Disable' }));
    await waitFor(() =>
      expect(calls.caseBodies.at(-1)).toMatchObject({ method: 'PATCH', body: { enabled: false } }),
    );

    (await rowOf()).focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    menu = await screen.findByRole('menu', { name: 'Case actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Delete' }));
    const confirm = within(await screen.findByRole('dialog', { name: 'Delete the case?' }));
    expect(calls.caseBodies.some((c) => c.method === 'DELETE')).toBe(false);
    await user.click(confirm.getByRole('button', { name: 'Delete case' }));
    await waitFor(() =>
      expect(calls.caseBodies.at(-1)).toMatchObject({ method: 'DELETE', id: 'c1' }),
    );
  });

  it('gives a reader of the evaluation only the copy action', async () => {
    const { user } = open('/status/evaluation', REVIEWER);
    const row = (await screen.findByText('Come si isola un host infetto?')).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Case actions' });
    expect(labelsOf(menu)).toEqual(['Copy question']);
  });

  it('asks for expected documents or phrases, and hides them for an off-topic case', async () => {
    const { user, calls } = open('/status/evaluation', MANAGER);
    await user.click(await screen.findByRole('button', { name: 'New case' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    await user.type(dialog.getByRole('textbox', { name: /^Question/ }), 'Che tempo fa?');
    expect(
      dialog.getByText(/at least one expected document or one expected phrase/),
    ).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Save' })).toHaveAttribute('aria-disabled', 'true');
    await chooseOption(user, dialog.getByRole('combobox', { name: 'Case type' }), 'off_topic');
    expect(dialog.queryByRole('searchbox', { name: 'Search for a shared document' })).toBeNull();
    expect(dialog.queryByRole('textbox', { name: 'New phrase' })).toBeNull();
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.caseBodies).toHaveLength(1));
    expect(calls.caseBodies[0]?.body).toMatchObject({
      kind: 'off_topic',
      expected_document_ids: [],
      expected_phrases: [],
    });
  });

  it('writes the server refusal of a document in Italian', async () => {
    const { user } = open('/status/evaluation', MANAGER);
    server.use(
      http.post('/api/v1/evaluation/cases', () =>
        HttpResponse.json(errorBody('expected_document_not_shared'), { status: 422 }),
      ),
    );
    await user.click(await screen.findByRole('button', { name: 'New case' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    await user.type(dialog.getByRole('textbox', { name: /^Question/ }), 'Question');
    await user.type(dialog.getByRole('textbox', { name: 'New phrase' }), 'frase{Enter}');
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    expect(await dialog.findByText(/is not shared or no longer exists/)).toBeInTheDocument();
  });

  describe('YAML', () => {
    const downloads: string[] = [];
    beforeEach(() => {
      URL.createObjectURL = vi.fn(() => 'blob:yaml');
      URL.revokeObjectURL = vi.fn();
      vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
        this: HTMLAnchorElement,
      ) {
        downloads.push(this.download);
      });
    });
    afterEach(() => {
      vi.restoreAllMocks();
      downloads.length = 0;
    });

    it('exports the cases as a file and imports a chosen file', async () => {
      const { user, calls } = open('/status/evaluation', MANAGER);
      await user.click(await screen.findByRole('button', { name: 'Export YAML' }));
      await waitFor(() => expect(calls.exports).toBe(1));
      await waitFor(() => expect(downloads).toEqual(['evaluation-cases.yaml']));

      const input = screen.getByLabelText('YAML file of cases');
      await user.upload(
        input,
        new File(['cases:\n  - question: ciao\n'], 'casi.yaml', { type: 'application/yaml' }),
      );
      await waitFor(() => expect(calls.imports).toEqual(['cases:\n  - question: ciao\n']));
      expect(await screen.findByText('Imported 4 cases.')).toBeInTheDocument();
    });
  });
});

describe('Valutazione: esecuzioni', () => {
  const ORIGINAL = pollConfig.ms;
  beforeEach(() => {
    pollConfig.ms = 30;
  });
  afterEach(() => {
    pollConfig.ms = ORIGINAL;
  });

  it('lists runs with their numbers and a written status', async () => {
    open('/status/evaluation/runs', REVIEWER);
    const table = await screen.findByRole('table', { name: 'Evaluation runs' });
    const row = within(table).getByText('Base').closest('tr')!;
    expect(within(row).getByText('Completed')).toBeInTheDocument();
    expect(within(row).getByText('80%')).toBeInTheDocument();
    expect(within(row).getByText('0.55')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New run' })).toBeNull();
  });

  it('starts a run with a label and a provider, then polls until it is done', async () => {
    let polls = 0;
    const { user, calls, router } = open('/status/evaluation/runs', MANAGER, {
      runDetail: (id) => {
        if (id !== 'r9') return undefined;
        polls += 1;
        return polls < 3 ? running('r9', 'Nuova') : run({ id: 'r9', label: 'Nuova' });
      },
    });
    await user.click(await screen.findByRole('button', { name: 'New run' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New run' }));
    await user.type(dialog.getByRole('textbox', { name: /Label/ }), 'Nuova');
    await chooseOption(user, dialog.getByRole('combobox', { name: /Provider/ }), 'local');
    await user.click(dialog.getByRole('button', { name: 'Start' }));
    await waitFor(() =>
      expect(calls.runBodies).toEqual([{ label: 'Nuova', provider_id: 'local' }]),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/evaluation/runs/r9'));
    expect(await screen.findByText(/The run is in progress/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText(/The run is in progress/)).toBeNull());
    expect(polls).toBeGreaterThanOrEqual(3);
    expect(await screen.findByRole('table', { name: 'Results by case' })).toBeInTheDocument();
  });

  it('says a run is already going when the server answers 409', async () => {
    const { user } = open('/status/evaluation/runs', MANAGER);
    server.use(
      http.post('/api/v1/evaluation/runs', () =>
        HttpResponse.json(errorBody('run_in_progress'), { status: 409 }),
      ),
    );
    await user.click(await screen.findByRole('button', { name: 'New run' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New run' }));
    await user.click(dialog.getByRole('button', { name: 'Start' }));
    expect(await dialog.findByText('A run is already in progress.')).toBeInTheDocument();
  });

  it('copes with missing metrics, a deleted case and a document that is gone', async () => {
    open('/status/evaluation/runs/r1', REVIEWER, {
      runs: [
        run({
          metrics: { overall: { recall_at_5: null, mrr: 0.5 }, by_kind: {} },
          results: [
            {
              case_id: null,
              question: 'Caso cancellato',
              kind: 'exact',
              hit_rank: 1,
              passed: true,
              retrieved: [{ document_id: 'dx', title: null, score: 0.5, reason: 'exact' }],
            },
          ],
        }),
      ],
    });
    const summary = (await screen.findByRole('heading', { name: 'Summary' })).closest('section')!;
    expect(within(summary).getByText('Recall@5').nextElementSibling).toHaveTextContent('—');
    expect(await screen.findByText('Caso cancellato')).toBeInTheDocument();
    expect(screen.getByText(/Document no longer available/)).toBeInTheDocument();
  });

  it('shows the metrics by kind and each case with a written outcome', async () => {
    open('/status/evaluation/runs/r1', REVIEWER);
    const summary = (await screen.findByRole('heading', { name: 'Summary' })).closest('section')!;
    expect(within(summary).getByText('Recall@5').nextElementSibling).toHaveTextContent('80%');
    expect(within(summary).getByText('MRR').nextElementSibling).toHaveTextContent('0.55');
    expect(screen.getByRole('heading', { name: 'By case type: Exact' })).toBeInTheDocument();
    const table = await screen.findByRole('table', { name: 'Results by case' });
    const passed = within(table).getByText('Come si isola un host infetto?').closest('tr')!;
    expect(within(passed).getByText('Passed')).toBeInTheDocument();
    expect(within(passed).getByText(/Runbook ransomware/)).toBeInTheDocument();
    expect(within(passed).getByText(/score 0\.83 · semantic/)).toBeInTheDocument();
    const failed = within(table).getByText('CVE-2024-1234').closest('tr')!;
    expect(within(failed).getByText('Not passed')).toBeInTheDocument();
    expect(within(failed).getByText('No document found')).toBeInTheDocument();
  });

  it('compares with another run: deltas and the cases that changed', async () => {
    const other = run({
      id: 'r0',
      label: 'Prima',
      metrics: {
        overall: { recall_at_5: 0.6, recall_at_10: 0.9, mrr: 0.5, off_topic_rejection: 1 },
      },
      results: [
        {
          case_id: 'c1',
          question: 'Come si isola un host infetto?',
          kind: 'semantic',
          hit_rank: 4,
          passed: true,
          retrieved: [],
        },
        {
          case_id: 'c2',
          question: 'CVE-2024-1234',
          kind: 'exact',
          hit_rank: 1,
          passed: true,
          retrieved: [],
        },
      ],
    });
    const { user, router } = open('/status/evaluation/runs/r1', REVIEWER, {
      runs: [run(), other],
    });
    await screen.findByRole('table', { name: 'Results by case' });
    await chooseOption(user, screen.getByRole('combobox', { name: 'Compare with…' }), 'r0');
    await waitFor(() => expect(router.state.location.search).toBe('?compare=r0'));
    const metrics = await screen.findByRole('table', { name: 'Comparison with “Prima”' });
    const rowOf = (name: string) => within(metrics).getByText(name).closest('tr')!;
    expect(within(rowOf('Recall@5')).getByText('+20 pt')).toBeInTheDocument();
    expect(within(rowOf('Recall@10')).getByText('±0 pt')).toBeInTheDocument();
    expect(within(rowOf('MRR')).getByText('+0.05')).toBeInTheDocument();
    const changed = await screen.findByRole('table', {
      name: 'Cases whose outcome or rank changed',
    });
    const rank = within(changed).getByText('Come si isola un host infetto?').closest('tr')!;
    expect(within(rank).getByText('Rank changed: 4 → 2')).toBeInTheDocument();
    const worse = within(changed).getByText('CVE-2024-1234').closest('tr')!;
    expect(within(worse).getByText('No longer passed')).toBeInTheDocument();
  });

  it('opens a run from the row menu with Shift+F10 and offers the comparison', async () => {
    const { user, router } = open('/status/evaluation/runs', REVIEWER);
    const row = (await screen.findByText('Base')).closest('tr')!;
    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    const menu = await screen.findByRole('menu', { name: 'Run actions' });
    expect(labelsOf(menu)).toEqual(['Open run', 'Select for comparison']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Open run' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/evaluation/runs/r1'));
  });
});

describe('case dialog chip menus', () => {
  it('offers remove on an expected document and on an expected phrase', async () => {
    const { user } = open('/status/evaluation', MANAGER);
    await user.click(await screen.findByRole('button', { name: 'New case' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'New evaluation case' }));
    await user.type(dialog.getByRole('searchbox', { name: 'Search for a shared document' }), 'vpn');
    await user.click(await dialog.findByRole('button', { name: 'Add Guida VPN' }));
    await user.type(dialog.getByRole('textbox', { name: 'New phrase' }), 'accesso remoto{Enter}');
    for (const list of ['Expected documents', 'Expected phrases']) {
      fireEvent.contextMenu(
        within(dialog.getByRole('list', { name: new RegExp(list, 'i') })).getByRole('listitem'),
      );
      const menu = await screen.findByRole('menu');
      expect(within(menu).getByRole('menuitem', { name: /^Remove/ })).toBeInTheDocument();
      fireEvent.keyDown(menu, { key: 'Escape' });
    }
  });
});
