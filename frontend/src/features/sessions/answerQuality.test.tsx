import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { Message } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, READER_PERMISSIONS } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import {
  makeMessage,
  makeSession,
  mockSessionsBackend,
  OTHER_USER,
  type Call,
} from '../../test/sessions/fakeBackend';
import { INITIAL_LIVE_STATE, liveReducer } from './liveState';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const answer = (overrides: Partial<Message> = {}) =>
  makeMessage({
    id: 'a1',
    seq: 2,
    role: 'assistant',
    content: 'Risposta di prova.',
    model: 'claude-test',
    ...overrides,
  });

const withMessages = (list: Message[], session = makeSession()) => ({
  sessions: [session],
  messages: {
    s1: [makeMessage({ id: 'u1', seq: 1, content: 'Domanda?' }), ...list],
  },
});

/** Feedback endpoints, recording what was sent. */
function mockFeedback(store: Record<string, Message[]>, options: { fail?: boolean } = {}) {
  const calls: Call[] = [];
  server.use(
    http.put('/api/v1/sessions/:sid/messages/:mid/feedback', async ({ request, params }) => {
      const body = (await request.json()) as Record<string, unknown>;
      calls.push({ method: 'PUT', path: String(params['mid']), body, search: '' });
      if (options.fail) return HttpResponse.json(errorBody('internal'), { status: 500 });
      const mine = { reasons: [], note: null, ...body } as never;
      for (const m of store['s1'] ?? []) if (m.id === params['mid']) m.my_feedback = mine;
      return HttpResponse.json(mine);
    }),
    http.delete('/api/v1/sessions/:sid/messages/:mid/feedback', ({ params }) => {
      calls.push({ method: 'DELETE', path: String(params['mid']), body: null, search: '' });
      if (options.fail) return HttpResponse.json(errorBody('internal'), { status: 500 });
      for (const m of store['s1'] ?? []) if (m.id === params['mid']) m.my_feedback = null;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return calls;
}

describe('knowledge chip', () => {
  it('starts from "sì" on a new session and sends the choice only when changed', async () => {
    const { user, backend } = renderSessions('/sessions/new', {
      backend: {
        providers: [
          { id: 'claude', display_name: 'Claude', kind: 'claude', enabled: true, configured: true },
        ] as never,
        models: {
          claude: [{ id: 'claude-test', display_name: 'Claude Test', context_window: null }],
        },
        sessions: [],
      },
    });
    const chip = await screen.findByRole('button', { name: 'Model knowledge: yes' });
    await user.click(chip);
    const popover = within(await screen.findByRole('dialog', { name: 'Model knowledge' }));
    expect(popover.getByText(/answers only from the documents/)).toBeInTheDocument();
    await user.click(popover.getByRole('switch'));
    expect(screen.getByRole('button', { name: 'Model knowledge: no' })).toBeInTheDocument();

    await waitFor(() =>
      expect(screen.getByRole('button', { name: /^Model: Claude/ })).toBeVisible(),
    );
    await user.type(screen.getByRole('textbox', { name: 'Your question' }), 'Ciao{Enter}');
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'POST')).toBe(true));
    const post = backend.calls.find((c) => c.method === 'POST' && c.path === '/sessions');
    expect(post?.body).toMatchObject({ model_knowledge: false });
  });

  it('starts from the instance default of the account', async () => {
    mockAuthServer(makeMe({ permissions: READER_PERMISSIONS, modelKnowledgeDefault: false }));
    mockSessionsBackend({ sessions: [] });
    renderApp('/sessions/new');
    expect(await screen.findByRole('button', { name: 'Model knowledge: no' })).toBeInTheDocument();
  });

  it('shows the setting as plain text next to "Sola lettura" for a read-level viewer', async () => {
    renderSessions('/sessions/s1', {
      backend: withMessages(
        [answer()],
        makeSession({
          owned: false,
          owner_id: OTHER_USER,
          owner_display_name: 'Bruno Verdi',
          visibility: 'shared',
          my_level: 'read',
          model_knowledge: false,
        }),
      ),
    });
    expect(await screen.findAllByText('Read only')).not.toHaveLength(0);
    expect(screen.getByText('Model knowledge: no')).toBeInTheDocument();
    expect(screen.queryByRole('switch')).toBeNull();
  });

  it('shows the session value in the chat and the owner changes it with a PATCH', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
      backend: withMessages([answer()], makeSession({ model_knowledge: false })),
    });
    const chip = await screen.findByRole('button', { name: 'Model knowledge: no' });
    await user.click(chip);
    await user.click(within(await screen.findByRole('dialog')).getByRole('switch'));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        model_knowledge: true,
      }),
    );
    expect(await screen.findByRole('button', { name: 'Model knowledge: yes' })).toBeInTheDocument();
  });

  it('is read-only for someone who is not the owner', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: withMessages(
        [answer()],
        makeSession({
          owned: false,
          owner_id: OTHER_USER,
          owner_display_name: 'Bruno Verdi',
          visibility: 'shared',
          my_level: 'write',
          model_knowledge: true,
        }),
      ),
    });
    await user.click(await screen.findByRole('button', { name: 'Model knowledge: yes' }));
    const popover = within(await screen.findByRole('dialog'));
    expect(popover.queryByRole('switch')).toBeNull();
    expect(popover.getByText(/Only whoever created the session/)).toBeInTheDocument();
  });

  it('treats a session without the field as "sì"', async () => {
    renderSessions('/sessions/s1', { backend: withMessages([answer()]) });
    expect(await screen.findByRole('button', { name: 'Model knowledge: yes' })).toBeInTheDocument();
  });
});

describe('grounding label', () => {
  it.each([
    ['none', true, 'NO SOURCES · MODEL KNOWLEDGE'],
    ['none', false, 'NO SOURCES'],
    ['partial', true, 'PARTLY SOURCED'],
  ] as const)('grounding %s with model knowledge %s reads "%s"', async (grounding, mk, text) => {
    renderSessions('/sessions/s1', {
      backend: withMessages([answer({ grounding, model_knowledge: mk })]),
    });
    const article = await screen.findByRole('article', { name: 'Answer' });
    const tag = within(article).getByText(text, { exact: true });
    expect(tag).toBeInTheDocument();
    expect(tag).toHaveAttribute('title');
  });

  it('shows nothing for sourced, null and missing grounding', async () => {
    renderSessions('/sessions/s1', {
      backend: withMessages([
        answer({ id: 'a1', grounding: 'sourced' }),
        answer({ id: 'a2', seq: 3, grounding: null }),
        answer({ id: 'a3', seq: 4 }),
      ]),
    });
    await screen.findAllByRole('article', { name: 'Answer' });
    expect(screen.queryByText(/NO SOURCES|PARTLY SOURCED/)).toBeNull();
  });

  it('keeps the grounding that answer.done carries in the live answer', () => {
    let state = INITIAL_LIVE_STATE;
    const send = (name: string, data: Record<string, unknown>) => {
      state = liveReducer(state, { type: 'event', name, data });
    };
    send('answer.started', { message_id: 'm', asker_id: 'u' });
    expect(state.live?.grounding).toBeNull();
    send('answer.done', { message_id: 'm', status: 'complete', grounding: 'partial' });
    expect(state.live?.grounding).toBe('partial');
    send('answer.started', { message_id: 'n', asker_id: 'u' });
    send('answer.done', { message_id: 'n', status: 'complete', grounding: 'weird' });
    expect(state.live?.grounding).toBeNull();
  });
});

describe('answer feedback', () => {
  it('thumbs up sends PUT and is pressed; pressing again removes it', async () => {
    const data = withMessages([answer()]);
    const calls = mockFeedback(data.messages);
    const { user } = renderSessions('/sessions/s1', { backend: data });
    const up = await screen.findByRole('button', { name: 'Helpful answer' });
    expect(up).toHaveAttribute('aria-pressed', 'false');
    await user.click(up);
    await waitFor(() => expect(up).toHaveAttribute('aria-pressed', 'true'));
    expect(calls[0]).toMatchObject({ method: 'PUT', path: 'a1', body: { rating: 'up' } });
    await user.click(up);
    await waitFor(() => expect(up).toHaveAttribute('aria-pressed', 'false'));
    expect(calls.at(-1)).toMatchObject({ method: 'DELETE', path: 'a1' });
  });

  it('thumbs down opens reasons and a note, saves them, and Rimuovi deletes', async () => {
    const data = withMessages([answer()]);
    const calls = mockFeedback(data.messages);
    const { user } = renderSessions('/sessions/s1', { backend: data });
    await user.click(await screen.findByRole('button', { name: 'Unhelpful answer' }));
    const panel = within(await screen.findByRole('dialog', { name: /Why is the answer/ }));
    expect(panel.getAllByRole('checkbox').map((c) => c.closest('label')?.textContent)).toEqual([
      'Wrong source',
      'Missing source',
      'Made up',
      'Incomplete',
      'Other',
    ]);
    expect(panel.queryByRole('button', { name: 'Remove' })).toBeNull();
    await user.click(panel.getByRole('checkbox', { name: 'Made up' }));
    await user.click(panel.getByRole('checkbox', { name: 'Missing source' }));
    await user.type(panel.getByRole('textbox', { name: /Note/ }), 'Manca il passo 3');
    await user.click(panel.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]?.body).toEqual({
      rating: 'down',
      reasons: ['invented', 'missing_source'],
      note: 'Manca il passo 3',
    });
    const down = screen.getByRole('button', { name: 'Unhelpful answer' });
    await waitFor(() => expect(down).toHaveAttribute('aria-pressed', 'true'));

    await user.click(down);
    const again = within(await screen.findByRole('dialog', { name: /Why is the answer/ }));
    expect(again.getByRole('checkbox', { name: 'Made up' })).toBeChecked();
    await user.click(again.getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(calls.at(-1)?.method).toBe('DELETE'));
    await waitFor(() => expect(down).toHaveAttribute('aria-pressed', 'false'));
  });

  it('goes back to the previous state when the server refuses', async () => {
    const data = withMessages([answer()]);
    mockFeedback(data.messages, { fail: true });
    const { user } = renderSessions('/sessions/s1', { backend: data });
    const up = await screen.findByRole('button', { name: 'Helpful answer' });
    await user.click(up);
    expect(await screen.findByText(/Could not save the feedback/)).toBeInTheDocument();
    await waitFor(() => expect(up).toHaveAttribute('aria-pressed', 'false'));
  });

  it("shows the counts when the server sends them and the caller's own choice", async () => {
    renderSessions('/sessions/s1', {
      backend: withMessages([
        answer({
          feedback_summary: { up: 3, down: 1 },
          my_feedback: { rating: 'up', reasons: [], note: null },
        }),
      ]),
    });
    expect(await screen.findByText('3 helpful · 1 not helpful')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Helpful answer' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('is not offered on withheld, unfinished or question messages', async () => {
    renderSessions('/sessions/s1', {
      backend: withMessages([
        answer({ id: 'a1', redacted: true, content: '' }),
        answer({ id: 'a2', seq: 3, status: 'error', content: 'x' }),
      ]),
    });
    await screen.findAllByRole('article', { name: 'Answer' });
    expect(screen.queryByRole('button', { name: 'Helpful answer' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Unhelpful answer' })).toBeNull();
  });

  it('offers the same actions in the message menu, by right click and Shift+F10', async () => {
    const data = withMessages([answer({ my_feedback: { rating: 'up', reasons: [], note: null } })]);
    const calls = mockFeedback(data.messages);
    const { user } = renderSessions('/sessions/s1', { backend: data });
    const article = await screen.findByRole('article', { name: 'Answer' });
    await user.pointer({ keys: '[MouseRight]', target: article });
    const menu = await screen.findByRole('menu', { name: 'Message actions' });
    const labels = within(menu)
      .getAllByRole('menuitem')
      .map((i) => i.firstElementChild?.textContent);
    expect(labels).toEqual([
      'Copy text',
      'Show context',
      'Export answer…',
      'Mark as helpful',
      'Mark as not helpful…',
      'Remove feedback',
      'Regenerate',
      'Compare with…',
    ]);
    await user.click(within(menu).getByRole('menuitem', { name: 'Remove feedback' }));
    await waitFor(() => expect(calls[0]?.method).toBe('DELETE'));

    article.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Mark as not helpful…' }));
    expect(await screen.findByRole('dialog', { name: /Why is the answer/ })).toBeInTheDocument();
  });
});
