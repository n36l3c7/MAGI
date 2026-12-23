import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { Step, ToolCall, Verdict } from '../../api/tools';
import { errorBody, READER_PERMISSIONS } from '../../test/fixtures';
import {
  makeContext,
  makeMessage,
  makeSession,
  ME,
  OTHER_USER,
  type Backend,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { actionLabel, targetTypeLabel } from '../team/actionLabels';
import { settingLabel } from '../governance/settingsModel';
import { streamErrorText } from './errors';
import { INITIAL_LIVE_STATE, liveReducer, type LiveState } from './liveState';

const EDITOR = [...READER_PERMISSIONS, 'sessions.tools.approve', 'sessions.autonomy'];
const HASH = 'a'.repeat(64);

function makeCall(overrides: Partial<ToolCall> = {}): ToolCall {
  return {
    id: 'c1',
    step: 1,
    ordinal: 1,
    tool: 'search_knowledge',
    title: 'Search the knowledge base',
    kind: 'read',
    destructive: false,
    status: 'done',
    withheld: false,
    arguments: { query: 'phishing' },
    arguments_hash: HASH,
    question: null,
    summary: '3 passaggi trovati',
    result: 'Testo del risultato',
    truncated: false,
    error: null,
    tlp: 'amber',
    at_field_blocked: false,
    documents: [{ id: 'd1', title: 'Runbook ransomware', tlp: 'amber' }],
    decision: null,
    decision_note: null,
    decided_by: null,
    requested_at: '2026-12-20T10:00:00Z',
    expires_at: null,
    decided_at: null,
    started_at: '2026-12-20T10:00:00Z',
    completed_at: '2026-12-20T10:00:02Z',
    ...overrides,
  };
}

const writeCall = (overrides: Partial<ToolCall> = {}) =>
  makeCall({
    id: 'w1',
    tool: 'close_ticket',
    title: 'Close a ticket',
    kind: 'write',
    status: 'awaiting_confirmation',
    arguments: { ticket: 'T-1' },
    documents: [],
    tlp: null,
    summary: '',
    result: null,
    ...overrides,
  });

const questionCall = (overrides: Partial<ToolCall> = {}) =>
  makeCall({
    id: 'q1',
    tool: 'ask_user',
    kind: 'interaction',
    status: 'awaiting_answer',
    arguments: {},
    documents: [],
    tlp: null,
    summary: '',
    result: null,
    question: { question: 'È un server di prova?', options: ['Sì', 'No'] },
    ...overrides,
  });

function makeStep(calls: ToolCall[], overrides: Partial<Step> = {}): Step {
  return {
    step: 1,
    status: 'complete',
    text: 'Controllo la documentazione.',
    closing: false,
    input_tokens: 10,
    output_tokens: 5,
    reasoning_tokens: null,
    started_at: '2026-12-20T10:00:00Z',
    completed_at: '2026-12-20T10:00:02Z',
    calls,
    ...overrides,
  };
}

const question = makeMessage({ id: 'u1', seq: 1, author_id: ME.id });
const answer = makeMessage({
  id: 'm2',
  seq: 2,
  role: 'assistant',
  content: 'Risposta finale',
  provider: 'claude',
  model: 'claude-test',
  step_count: 2,
  tool_call_count: 1,
});

function serveSteps(steps: Step[], extra: Record<string, unknown> = {}) {
  server.use(
    http.get('/api/v1/sessions/:id/messages/:message/steps', () =>
      HttpResponse.json({
        message_id: 'm2',
        status: 'complete',
        withheld: false,
        tools: 'available',
        limit_reached: null,
        steps,
        ...extra,
      }),
    ),
  );
}

const saved = (message = answer): Partial<Backend> => ({
  messages: { s1: [question, message] },
});

const live = (): Partial<Backend> => ({ messages: { s1: [question] } });

/** Starts a live answer on the open session, once the channel is connected. */
async function startLive(backend: Backend) {
  await screen.findByRole('region', { name: 'Messaggi' }).catch(() => undefined);
  await waitFor(() => expect(backend.eventConnections('s1')).toBeGreaterThan(0));
  backend.emit('s1', 'answer.started', { message_id: 'm2', asker_id: ME.id });
}

const emit = (backend: Backend, name: string, data: Record<string, unknown>) =>
  backend.emit('s1', `answer.${name}`, { message_id: 'm2', ...data });

describe('steps of a saved answer', () => {
  it('are closed once done and show arguments, TLP, summary, result and duration', async () => {
    serveSteps([makeStep([makeCall()]), makeStep([], { step: 2, text: 'Risposta finale' })]);
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });

    const toggle = await screen.findByRole('button', { name: /Passi/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await user.click(toggle);

    const call = await screen.findByRole('article', { name: 'Cerca nella conoscenza' });
    expect(call).toHaveTextContent('"query": "phishing"');
    expect(call).toHaveTextContent('fatto');
    expect(call).toHaveTextContent('TLP:AMBER');
    expect(call).toHaveTextContent('3 passaggi trovati');
    expect(call).toHaveTextContent('2 s');
    expect(screen.getByText('Controllo la documentazione.')).toBeInTheDocument();
    // The last step without calls is the answer itself.
    expect(screen.queryByText('Passo 2')).not.toBeInTheDocument();

    await user.click(within(call).getByRole('button', { name: 'Mostra il risultato' }));
    expect(within(call).getByText('Testo del risultato')).toBeInTheDocument();
    expect(within(call).getByRole('button', { name: 'Runbook ransomware' })).toBeInTheDocument();
  });

  it('offers the same actions by right click and by button', async () => {
    serveSteps([makeStep([makeCall()])]);
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Passi/ }));
    const call = await screen.findByRole('article', { name: 'Cerca nella conoscenza' });

    fireEvent.contextMenu(call);
    const menu = screen.getByRole('menu', { name: 'Azioni sulla chiamata' });
    for (const name of [
      'Copia argomenti',
      'Copia risultato',
      'Apri documento',
      'Mostra contesto del passo',
    ]) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
    await user.keyboard('{Escape}');
    await user.click(
      within(call).getByRole('button', {
        name: 'Azioni per la chiamata «Cerca nella conoscenza»',
      }),
    );
    expect(screen.getByRole('menuitem', { name: 'Copia argomenti' })).toBeInTheDocument();
  });

  it('shows the context of a step', async () => {
    serveSteps([makeStep([makeCall()])]);
    server.use(
      http.get('/api/v1/sessions/:id/messages/:message/steps/:step/context', () =>
        HttpResponse.json({
          step: 1,
          tool_choice: 'auto',
          tools: [{ name: 'search_knowledge', description: 'Search.', parameters: {} }],
          context: makeContext(),
          appended: [],
        }),
      ),
    );
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Passi/ }));
    fireEvent.contextMenu(await screen.findByRole('article', { name: 'Cerca nella conoscenza' }));
    await user.click(screen.getByRole('menuitem', { name: 'Mostra contesto del passo' }));
    const dialog = await screen.findByRole('dialog', { name: 'Contesto del passo 1' });
    expect(await within(dialog).findByText('Strumenti dichiarati')).toBeInTheDocument();
  });

  it('hides a call whose document the reader may not read', async () => {
    serveSteps([
      makeStep([
        makeCall({
          withheld: true,
          arguments: {},
          summary: '',
          result: null,
          tlp: null,
          documents: [],
        }),
      ]),
    ]);
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Passi/ }));
    const call = await screen.findByRole('article', { name: 'Cerca nella conoscenza' });
    expect(call).toHaveTextContent('Contenuto non visibile');
    expect(
      within(call).queryByRole('button', { name: 'Mostra il risultato' }),
    ).not.toBeInTheDocument();
    fireEvent.contextMenu(call);
    expect(screen.getByRole('menuitem', { name: 'Copia argomenti' })).toBeDisabled();
    expect(screen.getByRole('menuitem', { name: 'Copia risultato' })).toBeDisabled();
  });
});

describe('the live run', () => {
  it('builds the same state from events and from a snapshot', () => {
    const feed = (state: LiveState, name: string, data: Record<string, unknown>) =>
      liveReducer(state, {
        type: 'event',
        name: `answer.${name}`,
        data: { message_id: 'm2', ...data },
      });
    const call = makeCall({ status: 'running' });
    const done = makeCall();
    let told = feed(INITIAL_LIVE_STATE, 'started', {});
    told = feed(told, 'tool_call', { call });
    told = feed(told, 'phase', { phase: 'tools', step: 1 });
    told = feed(told, 'tool_result', { call: done });
    const step: Partial<Step> = makeStep([]);
    delete step.calls;
    told = feed(told, 'step', { step });
    told = feed(told, 'limit', { step: 1, limit: 'steps' });

    const snapshot = feed(INITIAL_LIVE_STATE, 'snapshot', {
      phase: 'tools',
      phases: [{ phase: 'tools', step: 1 }],
      text: '',
      steps: [makeStep([done])],
      limit: 'steps',
    });
    expect(told.live?.steps).toEqual(snapshot.live?.steps);
    expect(told.live?.phase).toBe('tools');
    expect(told.live?.limit).toBe('steps');

    // A withheld answer drops everything and takes nothing more.
    let lost = feed(told, 'withheld', {});
    lost = feed(lost, 'tool_call', { call });
    expect(lost.live?.steps).toEqual([]);
  });

  it('opens the steps and names the tool in use in the phase indicator', async () => {
    const { backend } = renderSessions('/sessioni/s1', { backend: live() });
    await startLive(backend);
    emit(backend, 'tool_call', { call: makeCall({ status: 'running' }) });
    emit(backend, 'phase', { phase: 'tools', step: 1 });

    const phases = await screen.findByRole('list', { name: 'Fasi della risposta' });
    await waitFor(() => expect(phases).toHaveTextContent('Strumenti'));
    expect(phases).toHaveTextContent('Cerca nella conoscenza');
    expect(screen.getByRole('button', { name: /Passi/ })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('article', { name: 'Cerca nella conoscenza' })).toHaveTextContent(
      'in corso',
    );
    // The stop button stays during the tool phase.
    expect(screen.getByRole('button', { name: /Ferma|Interrompi/ })).toBeInTheDocument();
  });
});

describe('confirmation box', () => {
  async function waiting(options: Parameters<typeof renderSessions>[1] = {}) {
    const bodies: unknown[] = [];
    server.use(
      http.post('/api/v1/sessions/:id/tool-calls/:call/decision', async ({ request }) => {
        const body = (await request.json()) as { decision: string };
        bodies.push(body);
        return HttpResponse.json(
          writeCall({
            status: body.decision === 'deny' ? 'denied' : 'approved',
            decision: body.decision as ToolCall['decision'],
            decided_by: { id: ME.id, display_name: 'Alice Rossi', deleted: false },
            decided_at: '2026-12-20T10:00:05Z',
          }),
        );
      }),
    );
    const view = renderSessions('/sessioni/s1', {
      permissions: EDITOR,
      ...options,
      backend: { ...live(), ...options.backend },
    });
    await startLive(view.backend);
    emit(view.backend, 'confirmation_wanted', { call: writeCall() });
    const box = await screen.findByRole('region', { name: 'Conferma per «Close a ticket»' });
    return { ...view, box, bodies };
  }

  it('never offers the session for a destructive tool', async () => {
    const view = await waiting();
    emit(view.backend, 'confirmation_wanted', {
      call: writeCall({ id: 'w2', title: 'Wipe host', tool: 'wipe', destructive: true }),
    });
    const box = await screen.findByRole('region', { name: 'Conferma per «Wipe host»' });
    expect(within(box).getByRole('alert')).toHaveTextContent('Azione distruttiva');
    expect(within(box).getByRole('button', { name: /Approva una volta/ })).toBeInTheDocument();
    expect(within(box).getByRole('button', { name: /Nega/ })).toBeInTheDocument();
    expect(within(box).queryByRole('button', { name: /per questa sessione/ })).toBeNull();
  });

  it('asks again, and says why, when the tool changed after the approval', async () => {
    const view = await waiting();
    await view.user.click(within(view.box).getByRole('button', { name: /Approva una volta/ }));
    await waitFor(() => expect(within(view.box).getByRole('status')).toBeInTheDocument());
    emit(view.backend, 'confirmation_decided', {
      call: writeCall({ status: 'approved', decision: 'once' }),
    });
    emit(view.backend, 'confirmation_wanted', { call: writeCall({ destructive: true }) });
    await waitFor(() => expect(screen.getByText(/è cambiato dopo/)).toBeInTheDocument());
    const box = screen.getByRole('region', { name: 'Conferma per «Close a ticket»' });
    expect(within(box).getByRole('button', { name: /Approva una volta/ })).toBeEnabled();
  });

  it('takes the focus and shows the exact arguments', async () => {
    const { box } = await waiting();
    await waitFor(() => expect(box).toHaveFocus());
    expect(box).toHaveTextContent('"ticket": "T-1"');
    expect(box).toHaveTextContent('durante la tua domanda');
  });

  it.each([
    ['Approva una volta', 'once', 'Approvato una volta'],
    ['Approva per questa sessione', 'session', 'Approvato per questa sessione'],
    ['Nega', 'deny', 'Negato'],
  ])('sends %s and shows who decided', async (label, decision, shown) => {
    const { box, bodies, user } = await waiting();
    await user.click(within(box).getByRole('button', { name: label }));
    expect(await within(box).findByRole('status')).toHaveTextContent(`${shown} · da Alice Rossi`);
    expect(bodies).toEqual([{ decision, arguments_hash: HASH }]);
  });

  it('decides from the keyboard and sends the note only with a refusal', async () => {
    const { box, bodies, user } = await waiting();
    await user.type(within(box).getByRole('textbox'), 'non ora 1');
    expect(bodies).toEqual([]);
    box.focus();
    await user.keyboard('3');
    await waitFor(() =>
      expect(bodies).toEqual([{ decision: 'deny', arguments_hash: HASH, note: 'non ora 1' }]),
    );
  });

  it('offers the decisions on right click', async () => {
    const { box } = await waiting();
    fireEvent.contextMenu(box);
    const menu = screen.getByRole('menu', { name: 'Azioni sulla conferma' });
    expect(within(menu).getByRole('menuitem', { name: 'Approva una volta' })).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Copia argomenti' })).toBeInTheDocument();
  });

  it('is disabled with an explanation without the permission', async () => {
    const { box, user, bodies } = await waiting({ permissions: READER_PERMISSIONS });
    expect(within(box).getByRole('button', { name: 'Approva una volta' })).toBeDisabled();
    expect(box).toHaveTextContent('Il tuo ruolo non può confermare');
    await user.click(box);
    await user.keyboard('1');
    expect(bodies).toEqual([]);
    expect(box).toBeInTheDocument();
  });

  it('is disabled for the read level', async () => {
    const { box } = await waiting({
      backend: {
        sessions: [
          makeSession({
            owned: false,
            owner_id: OTHER_USER,
            visibility: 'shared',
            my_level: 'read',
          }),
        ],
      },
    });
    expect(within(box).getByRole('button', { name: 'Nega' })).toBeDisabled();
    expect(box).toHaveTextContent('Serve il livello di scrittura');
  });
});

describe('question box', () => {
  async function asked() {
    const bodies: unknown[] = [];
    server.use(
      http.post('/api/v1/sessions/:id/tool-calls/:call/answer', async ({ request }) => {
        bodies.push(await request.json());
        return HttpResponse.json(
          questionCall({
            status: 'done',
            decision: 'answer',
            decision_note: 'No',
            decided_by: { id: ME.id, display_name: 'Alice Rossi', deleted: false },
            decided_at: '2026-12-20T10:00:05Z',
          }),
        );
      }),
    );
    const view = renderSessions('/sessioni/s1', { backend: live() });
    await startLive(view.backend);
    emit(view.backend, 'question', { call: questionCall() });
    const box = await screen.findByRole('region', { name: 'Domanda del modello' });
    return { ...view, box, bodies };
  }

  it('sends an option and shows who answered what', async () => {
    const { box, bodies, user } = await asked();
    await user.click(within(box).getByRole('button', { name: 'No' }));
    expect(await within(box).findByRole('status')).toHaveTextContent('Risposto da Alice Rossi');
    expect(within(box).getByRole('status')).toHaveTextContent('No');
    expect(bodies).toEqual([{ option: 1 }]);
  });

  it('sends a free text, or an option by number', async () => {
    const { box, bodies, user } = await asked();
    await user.type(within(box).getByRole('textbox'), 'È di collaudo');
    await user.click(within(box).getByRole('button', { name: 'Invia risposta' }));
    await waitFor(() => expect(bodies).toEqual([{ text: 'È di collaudo' }]));
  });

  it('answers with the number keys and has a context menu', async () => {
    const { box, bodies, user } = await asked();
    await waitFor(() => expect(box).toHaveFocus());
    fireEvent.contextMenu(box);
    expect(screen.getByRole('menuitem', { name: 'Copia domanda' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    box.focus();
    await user.keyboard('1');
    await waitFor(() => expect(bodies).toEqual([{ option: 0 }]));
  });
});

describe('verdict, limits and tool support', () => {
  const verdict: Verdict = {
    id: 'v1',
    origin: 'model',
    message_id: 'm2',
    step: 2,
    verdict: 'true_positive',
    confidence: 80,
    severity: 'high',
    set_by: { id: ME.id, display_name: 'Alice Rossi', deleted: false },
    created_at: '2026-12-20T10:00:05Z',
  };

  it('stamps the header with the verdict and keeps its history', async () => {
    server.use(
      http.get('/api/v1/sessions/:id/verdict', () =>
        HttpResponse.json({ current: verdict, history: [verdict], withheld: false }),
      ),
    );
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });
    const stamp = await screen.findByRole('button', { name: /Verdetto: Vero positivo/ });
    expect(stamp).toHaveTextContent('confidenza 80% · gravità alta');
    fireEvent.contextMenu(stamp);
    expect(screen.getByRole('menuitem', { name: 'Copia verdetto' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(stamp);
    expect(
      await screen.findByRole('dialog', { name: 'Cronologia dei verdetti' }),
    ).toHaveTextContent('Passo 2');
    expect(stamp).toHaveTextContent('dal modello');
  });

  it('lets a writer set the verdict from the stamp', async () => {
    const bodies: unknown[] = [];
    const mine: Verdict = {
      ...verdict,
      id: 'v2',
      origin: 'person',
      message_id: null,
      step: null,
      verdict: 'false_positive',
    };
    let stands = { current: verdict, history: [verdict], withheld: false };
    server.use(
      http.get('/api/v1/sessions/:id/verdict', () => HttpResponse.json(stands)),
      http.put('/api/v1/sessions/:id/verdict', async ({ request }) => {
        bodies.push(await request.json());
        stands = { current: mine, history: [mine, verdict], withheld: false };
        return HttpResponse.json(stands);
      }),
    );
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });
    const stamp = await screen.findByRole('button', { name: /Verdetto: Vero positivo/ });
    fireEvent.contextMenu(stamp);
    await user.click(screen.getByRole('menuitem', { name: 'Imposta verdetto' }));
    const dialog = await screen.findByRole('dialog', { name: 'Imposta verdetto' });
    const confidence = await within(dialog).findByRole('spinbutton', { name: /Confidenza/ });
    await user.clear(confidence);
    await user.type(confidence, '101');
    expect(within(dialog).getByRole('button', { name: 'Salva verdetto' })).toBeDisabled();
    await user.clear(confidence);
    await user.type(confidence, '90');
    await user.click(within(dialog).getByRole('button', { name: 'Salva verdetto' }));
    await waitFor(() =>
      expect(bodies).toEqual([{ verdict: 'true_positive', severity: 'high', confidence: 90 }]),
    );
    expect(
      await screen.findByRole('button', { name: /Falso positivo.*da una persona/ }),
    ).toBeInTheDocument();
  });

  it('sets a first verdict from the session menu, not for a reader', async () => {
    const writer = renderSessions('/sessioni/s1', { backend: saved() });
    await writer.user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await writer.user.click(screen.getByRole('menuitem', { name: 'Imposta verdetto' }));
    expect(await screen.findByRole('dialog', { name: 'Imposta verdetto' })).toBeInTheDocument();
    writer.unmount();

    server.use(
      http.get('/api/v1/sessions/:id/verdict', () =>
        HttpResponse.json({ current: verdict, history: [verdict], withheld: false }),
      ),
    );
    const reader = renderSessions('/sessioni/s1', {
      permissions: EDITOR,
      backend: {
        ...saved(),
        sessions: [
          makeSession({
            owned: false,
            owner_id: OTHER_USER,
            visibility: 'shared',
            my_level: 'read',
          }),
        ],
      },
    });
    const stamp = await screen.findByRole('button', { name: /Verdetto: Vero positivo/ });
    fireEvent.contextMenu(stamp);
    expect(screen.queryByRole('menuitem', { name: 'Imposta verdetto' })).not.toBeInTheDocument();
    await reader.user.keyboard('{Escape}');
    await reader.user.click(screen.getByRole('button', { name: 'Altre azioni' }));
    expect(screen.queryByRole('menuitem', { name: 'Imposta verdetto' })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Strumenti approvati' })).not.toBeInTheDocument();
  });

  it('warns that a write of unknown outcome must be checked', async () => {
    const call = writeCall({
      status: 'effect_unknown',
      decision: 'once',
      error: 'timeout',
      documents: [{ id: 'd1', title: 'Runbook', tlp: 'amber', version: { id: 'ver3', number: 3 } }],
    });
    serveSteps([makeStep([call])]);
    const { user } = renderSessions('/sessioni/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Passi/ }));
    const article = await screen.findByRole('article', { name: 'Close a ticket' });
    expect(article).toHaveTextContent('esito sconosciuto');
    expect(within(article).getByRole('alert')).toHaveTextContent(/persona deve controllare/);
    expect(within(article).getByRole('button', { name: /Runbook · v/ })).toHaveTextContent('3');
  });

  it.each([
    ['tokens', /token della risposta/],
    ['waiting', /in attesa di una persona/],
  ] as const)('explains the %s limit and offers to continue', async (limit, text) => {
    renderSessions('/sessioni/s1', { backend: saved({ ...answer, limit_reached: limit }) });
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continua' })).toBeInTheDocument();
  });

  it('says which limit ended the run and continues from it', async () => {
    const paths: string[] = [];
    server.use(
      http.post('/api/v1/sessions/:id/messages/:message/continue', ({ request }) => {
        paths.push(new URL(request.url).pathname);
        return HttpResponse.json(errorBody('nothing_to_continue'), { status: 409 });
      }),
    );
    const { user } = renderSessions('/sessioni/s1', {
      backend: saved({ ...answer, limit_reached: 'steps' }),
    });
    expect(await screen.findByText('Limite raggiunto: numero di passi.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Continua' }));
    expect(await screen.findByText('Non c’è niente da continuare.')).toBeInTheDocument();
    expect(paths).toEqual(['/api/v1/sessions/s1/messages/m2/continue']);
  });

  it('offers no continue to a reader', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        ...saved({ ...answer, limit_reached: 'time' }),
        sessions: [
          makeSession({
            owned: false,
            owner_id: OTHER_USER,
            visibility: 'shared',
            my_level: 'read',
          }),
        ],
      },
    });
    expect(await screen.findByText('Limite raggiunto: tempo.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Continua' })).not.toBeInTheDocument();
  });

  it('says that the model used no tools', async () => {
    renderSessions('/sessioni/s1', {
      backend: saved({ ...answer, tools: 'unsupported', tool_call_count: 0 }),
    });
    expect(await screen.findByText(/non usa strumenti/)).toBeInTheDocument();
  });

  it('badges the sessions where something waits', async () => {
    server.use(
      http.get('/api/v1/tool-calls/pending', () =>
        HttpResponse.json({
          items: [{ session_id: 's1', session_title: 'x', message_id: 'm2', call: writeCall() }],
        }),
      ),
    );
    renderSessions('/sessioni');
    expect((await screen.findAllByText('Da confermare')).length).toBeGreaterThan(0);
  });
});

describe('session settings', () => {
  async function openSettings(permissions: string[], backend: Partial<Backend> = {}) {
    const view = renderSessions('/sessioni/s1', { permissions, backend });
    await view.user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await view.user.click(screen.getByRole('menuitem', { name: /Impostazioni/ }));
    const dialog = await screen.findByRole('dialog', { name: /Impostazioni/ });
    return { ...view, dialog };
  }

  it('switches autonomy on with the permission', async () => {
    const { dialog, user, backend } = await openSettings(EDITOR);
    await user.click(within(dialog).getByRole('switch', { name: /^Autonomia/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.method === 'PATCH').map((c) => c.body)).toEqual([
        { autonomy: true },
      ]),
    );
  });

  it('shows everyone the limits and cannot be switched on without the permission', async () => {
    const view = renderSessions('/sessioni/s1', {
      permissions: READER_PERMISSIONS,
      me: {
        tool_steps_manual: 3,
        tool_steps_default: 8,
        tool_steps_investigation: 20,
        verdict_confidence_floor: 70,
      },
    });
    await view.user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await view.user.click(screen.getByRole('menuitem', { name: /Impostazioni/ }));
    const dialog = await screen.findByRole('dialog', { name: /Impostazioni/ });
    const toggle = within(dialog).getByRole('switch', { name: /^Autonomia/ });
    expect(toggle).toBeDisabled();
    expect(dialog).toHaveTextContent('3 senza autonomia, 8 con autonomia, 20');
    expect(dialog).toHaveTextContent('almeno 70%');
  });

  it('lets a writer who may approve revoke approvals, also when not the owner', async () => {
    let revoked = '';
    server.use(
      http.get('/api/v1/sessions/:id/tool-approvals', () =>
        HttpResponse.json([
          {
            tool: 'close_ticket',
            title: 'Close a ticket',
            approved_by: { id: ME.id, display_name: 'Alice Rossi', deleted: false },
            approved_at: '2026-12-20T10:00:00Z',
            active: true,
          },
        ]),
      ),
      http.delete('/api/v1/sessions/:id/tool-approvals/:tool', ({ params }) => {
        revoked = String(params['tool']);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const { user } = renderSessions('/sessioni/s1', {
      permissions: EDITOR,
      backend: {
        sessions: [
          makeSession({
            owned: false,
            owner_id: OTHER_USER,
            visibility: 'shared',
            my_level: 'write',
          }),
        ],
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await user.click(screen.getByRole('menuitem', { name: 'Strumenti approvati' }));
    const dialog = await screen.findByRole('dialog', { name: 'Strumenti approvati' });
    const revoke = await within(dialog).findByRole('button', { name: 'Revoca «Close a ticket»' });
    fireEvent.contextMenu(revoke.closest('li')!);
    expect(screen.getByRole('menuitem', { name: 'Revoca' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(revoke);
    await waitFor(() => expect(revoked).toBe('close_ticket'));
  });
});

describe('labels of the new values', () => {
  it.each([
    'answer.continued',
    'tool_call.approved',
    'tool_call.denied',
    'tool_call.executed',
    'tool_call.finished',
    'tool_approval.revoked',
    'tool.updated',
    'session.verdict_set',
    'tool_call.answered',
    'tool_call.unanswered',
  ])('names the audit action %s', (code) => {
    expect(actionLabel(code)).not.toBe(code);
  });

  it.each(['tool', 'tool_call'])('names the target type %s', (code) => {
    expect(targetTypeLabel(code)).not.toBe(code);
  });

  it.each([
    'tool_steps_manual',
    'tool_steps_default',
    'tool_steps_investigation',
    'run_max_minutes',
    'run_context_token_budget',
    'verdict_confidence_floor',
    'run_token_budget',
    'run_max_wait_hours',
    'tool_calls_per_step',
    'tool_result_max_chars',
    'tool_timeout_seconds',
    'tool_confirmation_hours',
  ])('names the setting %s', (key) => {
    expect(settingLabel(key)).not.toBeNull();
  });

  it.each(['budget_exceeded', 'no_answer'])('has a text for the answer error %s', (kind) => {
    expect(streamErrorText(kind)).not.toBe(streamErrorText('internal'));
  });
});
