import { listing } from '../../test/listing';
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
    question: { question: 'È un server di prova?', options: ['Yes', 'No'] },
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
  await screen.findByRole('region', { name: 'Messages' }).catch(() => undefined);
  await waitFor(() => expect(backend.eventConnections('s1')).toBeGreaterThan(0));
  backend.emit('s1', 'answer.started', { message_id: 'm2', asker_id: ME.id });
}

const emit = (backend: Backend, name: string, data: Record<string, unknown>) =>
  backend.emit('s1', `answer.${name}`, { message_id: 'm2', ...data });

describe('steps of a saved answer', () => {
  it('are closed once done and show arguments, TLP, summary, result and duration', async () => {
    serveSteps([makeStep([makeCall()]), makeStep([], { step: 2, text: 'Risposta finale' })]);
    const { user } = renderSessions('/sessions/s1', { backend: saved() });

    const toggle = await screen.findByRole('button', { name: /Steps/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await user.click(toggle);

    const call = await screen.findByRole('article', { name: 'Search the knowledge base' });
    expect(call).toHaveTextContent('"query": "phishing"');
    expect(call).toHaveTextContent('done');
    expect(call).toHaveTextContent('TLP:AMBER');
    expect(call).toHaveTextContent('3 passaggi trovati');
    expect(call).toHaveTextContent('2 s');
    expect(screen.getByText('Controllo la documentazione.')).toBeInTheDocument();
    // The last step without calls is the answer itself.
    expect(screen.queryByText('Step 2')).not.toBeInTheDocument();

    await user.click(within(call).getByRole('button', { name: 'Show result' }));
    expect(within(call).getByText('Testo del risultato')).toBeInTheDocument();
    expect(within(call).getByRole('button', { name: 'Runbook ransomware' })).toBeInTheDocument();
  });

  it('offers the same actions by right click and by button', async () => {
    serveSteps([makeStep([makeCall()])]);
    const { user } = renderSessions('/sessions/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Steps/ }));
    const call = await screen.findByRole('article', { name: 'Search the knowledge base' });

    fireEvent.contextMenu(call);
    const menu = screen.getByRole('menu', { name: 'Call actions' });
    for (const name of ['Copy arguments', 'Copy result', 'Open document', 'Show step context']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
    await user.keyboard('{Escape}');
    await user.click(
      within(call).getByRole('button', {
        name: 'Actions for call “Search the knowledge base”',
      }),
    );
    expect(screen.getByRole('menuitem', { name: 'Copy arguments' })).toBeInTheDocument();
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
    const { user } = renderSessions('/sessions/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Steps/ }));
    fireEvent.contextMenu(
      await screen.findByRole('article', { name: 'Search the knowledge base' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Show step context' }));
    const dialog = await screen.findByRole('dialog', { name: 'Context of step 1' });
    expect(await within(dialog).findByText('Declared tools')).toBeInTheDocument();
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
    const { user } = renderSessions('/sessions/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Steps/ }));
    const call = await screen.findByRole('article', { name: 'Search the knowledge base' });
    expect(call).toHaveTextContent('Content not visible');
    expect(within(call).queryByRole('button', { name: 'Show result' })).not.toBeInTheDocument();
    fireEvent.contextMenu(call);
    expect(screen.getByRole('menuitem', { name: 'Copy arguments' })).toBeDisabled();
    expect(screen.getByRole('menuitem', { name: 'Copy result' })).toBeDisabled();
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
    told = feed(told, 'limit_reached', { step: 1, limit: 'steps' });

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
    const { backend } = renderSessions('/sessions/s1', { backend: live() });
    await startLive(backend);
    emit(backend, 'tool_call', { call: makeCall({ status: 'running' }) });
    emit(backend, 'phase', { phase: 'tools', step: 1 });

    const phases = await screen.findByRole('list', { name: 'Answer phases' });
    await waitFor(() => expect(phases).toHaveTextContent('Tools'));
    expect(phases).toHaveTextContent('Search the knowledge base');
    expect(screen.getByRole('button', { name: /Steps/ })).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('article', { name: 'Search the knowledge base' })).toHaveTextContent(
      'running',
    );
    // The stop button stays during the tool phase.
    expect(screen.getByRole('button', { name: /Stop/ })).toBeInTheDocument();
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
    const view = renderSessions('/sessions/s1', {
      permissions: EDITOR,
      ...options,
      backend: { ...live(), ...options.backend },
    });
    await startLive(view.backend);
    emit(view.backend, 'confirmation_wanted', { call: writeCall() });
    const box = await screen.findByRole('region', { name: 'Confirmation for “Close a ticket”' });
    return { ...view, box, bodies };
  }

  it('never offers the session for a destructive tool', async () => {
    const view = await waiting();
    emit(view.backend, 'confirmation_wanted', {
      call: writeCall({ id: 'w2', title: 'Wipe host', tool: 'wipe', destructive: true }),
    });
    const box = await screen.findByRole('region', { name: 'Confirmation for “Wipe host”' });
    expect(within(box).getByRole('alert')).toHaveTextContent('Destructive action');
    expect(within(box).getByRole('button', { name: /Approve once/ })).toBeInTheDocument();
    expect(within(box).getByRole('button', { name: /Deny/ })).toBeInTheDocument();
    expect(within(box).queryByRole('button', { name: /for this session/ })).toBeNull();
  });

  it('asks again, and says why, when the tool changed after the approval', async () => {
    const view = await waiting();
    await view.user.click(within(view.box).getByRole('button', { name: /Approve once/ }));
    await waitFor(() => expect(within(view.box).getByRole('status')).toBeInTheDocument());
    emit(view.backend, 'confirmation_decided', {
      call: writeCall({ status: 'approved', decision: 'once' }),
    });
    emit(view.backend, 'confirmation_wanted', { call: writeCall({ destructive: true }) });
    await waitFor(() => expect(screen.getByText(/changed after/)).toBeInTheDocument());
    const box = screen.getByRole('region', { name: 'Confirmation for “Close a ticket”' });
    expect(within(box).getByRole('button', { name: /Approve once/ })).toBeEnabled();
  });

  it('takes the focus and shows the exact arguments', async () => {
    const { box } = await waiting();
    await waitFor(() => expect(box).toHaveFocus());
    expect(box).toHaveTextContent('"ticket": "T-1"');
    expect(box).toHaveTextContent('during your question');
  });

  it.each([
    ['Approve once', 'once', 'Approved once'],
    ['Approve for this session', 'session', 'Approved for this session'],
    ['Deny', 'deny', 'Denied'],
  ])('sends %s and shows who decided', async (label, decision, shown) => {
    const { box, bodies, user } = await waiting();
    await user.click(within(box).getByRole('button', { name: label }));
    expect(await within(box).findByRole('status')).toHaveTextContent(`${shown} · by Alice Rossi`);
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
    const menu = screen.getByRole('menu', { name: 'Confirmation actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Approve once' })).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Copy arguments' })).toBeInTheDocument();
  });

  it('is disabled with an explanation without the permission', async () => {
    const { box, user, bodies } = await waiting({ permissions: READER_PERMISSIONS });
    expect(within(box).getByRole('button', { name: 'Approve once' })).toBeDisabled();
    expect(box).toHaveTextContent('Your role cannot confirm');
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
    expect(within(box).getByRole('button', { name: 'Deny' })).toBeDisabled();
    expect(box).toHaveTextContent('needs write level');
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
    const view = renderSessions('/sessions/s1', { backend: live() });
    await startLive(view.backend);
    emit(view.backend, 'question', { call: questionCall() });
    const box = await screen.findByRole('region', { name: 'Question from the model' });
    return { ...view, box, bodies };
  }

  it('sends an option and shows who answered what', async () => {
    const { box, bodies, user } = await asked();
    await user.click(within(box).getByRole('button', { name: 'No' }));
    expect(await within(box).findByRole('status')).toHaveTextContent('Answered by Alice Rossi');
    expect(within(box).getByRole('status')).toHaveTextContent('No');
    expect(bodies).toEqual([{ option: 1 }]);
  });

  it('sends a free text, or an option by number', async () => {
    const { box, bodies, user } = await asked();
    await user.type(within(box).getByRole('textbox'), 'È di collaudo');
    await user.click(within(box).getByRole('button', { name: 'Send answer' }));
    await waitFor(() => expect(bodies).toEqual([{ text: 'È di collaudo' }]));
  });

  it('answers with the number keys and has a context menu', async () => {
    const { box, bodies, user } = await asked();
    await waitFor(() => expect(box).toHaveFocus());
    fireEvent.contextMenu(box);
    expect(screen.getByRole('menuitem', { name: 'Copy question' })).toBeInTheDocument();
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
    const { user } = renderSessions('/sessions/s1', { backend: saved() });
    const stamp = await screen.findByRole('button', { name: /Verdict: True positive/ });
    expect(stamp).toHaveTextContent('confidence 80% · severity high');
    fireEvent.contextMenu(stamp);
    expect(screen.getByRole('menuitem', { name: 'Copy verdict' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.click(stamp);
    expect(await screen.findByRole('dialog', { name: 'Verdict history' })).toHaveTextContent(
      'Step 2',
    );
    expect(stamp).toHaveTextContent('by the model');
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
    const { user } = renderSessions('/sessions/s1', { backend: saved() });
    const stamp = await screen.findByRole('button', { name: /Verdict: True positive/ });
    fireEvent.contextMenu(stamp);
    await user.click(screen.getByRole('menuitem', { name: 'Set verdict' }));
    const dialog = await screen.findByRole('dialog', { name: 'Set verdict' });
    const confidence = await within(dialog).findByRole('spinbutton', { name: /Confidence/ });
    await user.clear(confidence);
    await user.type(confidence, '101');
    expect(within(dialog).getByRole('button', { name: 'Save verdict' })).toBeDisabled();
    await user.clear(confidence);
    await user.type(confidence, '90');
    await user.click(within(dialog).getByRole('button', { name: 'Save verdict' }));
    await waitFor(() =>
      expect(bodies).toEqual([{ verdict: 'true_positive', severity: 'high', confidence: 90 }]),
    );
    expect(
      await screen.findByRole('button', { name: /False positive.*by a person/ }),
    ).toBeInTheDocument();
  });

  it('sets a first verdict from the session menu, not for a reader', async () => {
    const writer = renderSessions('/sessions/s1', { backend: saved() });
    await writer.user.click(await screen.findByRole('button', { name: 'More actions' }));
    await writer.user.click(screen.getByRole('menuitem', { name: 'Set verdict' }));
    expect(await screen.findByRole('dialog', { name: 'Set verdict' })).toBeInTheDocument();
    writer.unmount();

    server.use(
      http.get('/api/v1/sessions/:id/verdict', () =>
        HttpResponse.json({ current: verdict, history: [verdict], withheld: false }),
      ),
    );
    const reader = renderSessions('/sessions/s1', {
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
    const stamp = await screen.findByRole('button', { name: /Verdict: True positive/ });
    fireEvent.contextMenu(stamp);
    expect(screen.queryByRole('menuitem', { name: 'Set verdict' })).not.toBeInTheDocument();
    await reader.user.keyboard('{Escape}');
    await reader.user.click(screen.getByRole('button', { name: 'More actions' }));
    expect(screen.queryByRole('menuitem', { name: 'Set verdict' })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Approved tools' })).not.toBeInTheDocument();
  });

  it('warns that a write of unknown outcome must be checked', async () => {
    const call = writeCall({
      status: 'effect_unknown',
      decision: 'once',
      error: 'timeout',
      documents: [{ id: 'd1', title: 'Runbook', tlp: 'amber', version: { id: 'ver3', number: 3 } }],
    });
    serveSteps([makeStep([call])]);
    const { user } = renderSessions('/sessions/s1', { backend: saved() });
    await user.click(await screen.findByRole('button', { name: /Steps/ }));
    const article = await screen.findByRole('article', { name: 'Close a ticket' });
    expect(article).toHaveTextContent('unknown outcome');
    expect(within(article).getByRole('alert')).toHaveTextContent(/person must check/);
    expect(within(article).getByRole('button', { name: /Runbook · v/ })).toHaveTextContent('3');
  });

  it.each([
    ['tokens', /answer tokens/],
    ['waiting', /waiting for a person/],
  ] as const)('explains the %s limit and offers to continue', async (limit, text) => {
    renderSessions('/sessions/s1', { backend: saved({ ...answer, limit_reached: limit }) });
    expect(await screen.findByText(text)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument();
  });

  it('says which limit ended the run and continues from it', async () => {
    const paths: string[] = [];
    server.use(
      http.post('/api/v1/sessions/:id/messages/:message/continue', ({ request }) => {
        paths.push(new URL(request.url).pathname);
        return HttpResponse.json(errorBody('nothing_to_continue'), { status: 409 });
      }),
    );
    const { user } = renderSessions('/sessions/s1', {
      backend: saved({ ...answer, limit_reached: 'steps' }),
    });
    expect(await screen.findByText('Limit reached: number of steps.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    expect(await screen.findByText('There is nothing to continue.')).toBeInTheDocument();
    expect(paths).toEqual(['/api/v1/sessions/s1/messages/m2/continue']);
  });

  it('says that a restart interrupted the answer and goes on from it', async () => {
    const step = makeStep([writeCall({ status: 'done' })], { status: 'error', interrupted: true });
    serveSteps([step]);
    const { user } = renderSessions('/sessions/s1', {
      backend: saved({ ...answer, status: 'error', error_kind: 'interrupted' }),
    });
    expect(await screen.findByText('Interrupted by a restart of the server.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Steps/ }));
    expect(await screen.findByText('interrupted by a restart')).toBeInTheDocument();
  });

  it('notes that an answer was resumed, and offers no continue for another error', async () => {
    renderSessions('/sessions/s1', {
      backend: saved({
        ...answer,
        status: 'error',
        error_kind: 'unavailable',
        resumed_at: '2026-08-01T10:00:00Z',
      }),
    });
    expect(await screen.findByText('Resumed after a restart.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument();
  });

  it('offers no continue to a reader', async () => {
    renderSessions('/sessions/s1', {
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
    expect(await screen.findByText('Limit reached: time.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Continue' })).not.toBeInTheDocument();
  });

  it('says that the model used no tools', async () => {
    renderSessions('/sessions/s1', {
      backend: saved({ ...answer, tools: 'unsupported', tool_call_count: 0 }),
    });
    expect(await screen.findByText(/does not use tools/)).toBeInTheDocument();
  });

  it('badges the sessions where something waits', async () => {
    server.use(
      http.get('/api/v1/tool-calls/pending', () =>
        HttpResponse.json({
          items: [{ session_id: 's1', session_title: 'x', message_id: 'm2', call: writeCall() }],
        }),
      ),
    );
    renderSessions('/sessions');
    expect((await screen.findAllByText('To confirm')).length).toBeGreaterThan(0);
  });
});

describe('session settings', () => {
  async function openSettings(permissions: string[], backend: Partial<Backend> = {}) {
    const view = renderSessions('/sessions/s1', {
      permissions,
      backend,
      me: { tool_steps_default: 50 },
    });
    await view.user.click(await screen.findByRole('button', { name: 'More actions' }));
    await view.user.click(screen.getByRole('menuitem', { name: /settings/i }));
    const dialog = await screen.findByRole('dialog', { name: /settings/i });
    return { ...view, dialog };
  }

  it('switches autonomy on with the permission', async () => {
    const { dialog, user, backend } = await openSettings(EDITOR);
    await user.click(within(dialog).getByRole('switch', { name: /^Autonomy/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.method === 'PATCH').map((c) => c.body)).toEqual([
        { autonomy: true },
      ]),
    );
  });

  const autonomous = { autonomy: true, step_limit: null };
  const stepField = (dialog: HTMLElement) =>
    within(dialog).getByRole('spinbutton', { name: 'Step limit for this session' });
  const patches = (backend: Backend) =>
    backend.calls.filter((c) => c.method === 'PATCH').map((c) => c.body);

  it('asks for a step limit only with autonomy, up to the default', async () => {
    const { dialog, user, backend } = await openSettings(EDITOR, {
      sessions: [makeSession()],
    });
    expect(within(dialog).queryByRole('spinbutton')).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole('switch', { name: /^Autonomy/ }));
    const field = stepField(dialog);
    expect(field).toHaveAttribute('max', '50');
    expect(field).toHaveAttribute('placeholder', '50');
    await user.type(field, '51');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(patches(backend)).toEqual([]);
    await user.clear(field);
    await user.type(field, '20');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches(backend)).toEqual([{ autonomy: true, step_limit: 20 }]));
  });

  it('lets who manages the settings go up to 500', async () => {
    const { dialog } = await openSettings([...EDITOR, 'settings.manage'], {
      sessions: [makeSession(autonomous)],
    });
    expect(stepField(dialog)).toHaveAttribute('max', '500');
  });

  it('sends null when the limit is emptied', async () => {
    const { dialog, user, backend } = await openSettings(EDITOR, {
      sessions: [makeSession({ autonomy: true, step_limit: 300 })],
    });
    expect(stepField(dialog)).toHaveValue(300);
    await user.clear(stepField(dialog));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(patches(backend)).toEqual([{ step_limit: null }]));
  });

  it('shows why the server refuses a limit', async () => {
    const { dialog, user } = await openSettings(EDITOR, {
      sessions: [makeSession(autonomous)],
    });
    server.use(
      http.patch('/api/v1/sessions/:id', () =>
        HttpResponse.json(
          { detail: { code: 'step_limit_above_default', message: 'no' } },
          { status: 403 },
        ),
      ),
    );
    await user.type(stepField(dialog), '40');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'more steps than the default',
    );
  });

  it('shows everyone the limits and cannot be switched on without the permission', async () => {
    const view = renderSessions('/sessions/s1', {
      permissions: READER_PERMISSIONS,
      me: {
        tool_steps_manual: 3,
        tool_steps_default: 8,
        tool_steps_investigation: 20,
        verdict_confidence_floor: 70,
      },
    });
    await view.user.click(await screen.findByRole('button', { name: 'More actions' }));
    await view.user.click(screen.getByRole('menuitem', { name: /settings/i }));
    const dialog = await screen.findByRole('dialog', { name: /settings/i });
    const toggle = within(dialog).getByRole('switch', { name: /^Autonomy/ });
    expect(toggle).toBeDisabled();
    expect(dialog).toHaveTextContent('3 without autonomy, 8 with autonomy, 20');
    expect(dialog).toHaveTextContent('at least 70%');
  });

  it('lets a writer who may approve revoke approvals, also when not the owner', async () => {
    let revoked = '';
    server.use(
      http.get('/api/v1/sessions/:id/tool-approvals', () =>
        HttpResponse.json(
          listing([
            {
              tool: 'close_ticket',
              title: 'Close a ticket',
              approved_by: { id: ME.id, display_name: 'Alice Rossi', deleted: false },
              approved_at: '2026-12-20T10:00:00Z',
              active: true,
            },
          ]),
        ),
      ),
      http.delete('/api/v1/sessions/:id/tool-approvals/:tool', ({ params }) => {
        revoked = String(params['tool']);
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const { user } = renderSessions('/sessions/s1', {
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
    await user.click(await screen.findByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Approved tools' }));
    const dialog = await screen.findByRole('dialog', { name: 'Approved tools' });
    const revoke = await within(dialog).findByRole('button', { name: 'Revoke “Close a ticket”' });
    fireEvent.contextMenu(revoke.closest('li')!);
    expect(screen.getByRole('menuitem', { name: 'Revoke' })).toBeInTheDocument();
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
    'run_auto_resume_max',
    'run_parked_days',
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
