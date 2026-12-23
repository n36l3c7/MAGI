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
    const { user, backend } = renderSessions('/sessioni/nuova', {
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
    const chip = await screen.findByRole('button', { name: 'Conoscenza del modello: sì' });
    await user.click(chip);
    const popover = within(await screen.findByRole('dialog', { name: 'Conoscenza del modello' }));
    expect(popover.getByText(/risponde solo dai documenti/)).toBeInTheDocument();
    await user.click(popover.getByRole('switch'));
    expect(screen.getByRole('button', { name: 'Conoscenza del modello: no' })).toBeInTheDocument();

    await waitFor(() =>
      expect(screen.getByRole('button', { name: /^Modello: Claude/ })).toBeVisible(),
    );
    await user.type(screen.getByRole('textbox', { name: 'La tua domanda' }), 'Ciao{Enter}');
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'POST')).toBe(true));
    const post = backend.calls.find((c) => c.method === 'POST' && c.path === '/sessions');
    expect(post?.body).toMatchObject({ model_knowledge: false });
  });

  it('starts from the instance default of the account', async () => {
    mockAuthServer(makeMe({ permissions: READER_PERMISSIONS, modelKnowledgeDefault: false }));
    mockSessionsBackend({ sessions: [] });
    renderApp('/sessioni/nuova');
    expect(
      await screen.findByRole('button', { name: 'Conoscenza del modello: no' }),
    ).toBeInTheDocument();
  });

  it('shows the setting as plain text next to "Sola lettura" for a read-level viewer', async () => {
    renderSessions('/sessioni/s1', {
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
    expect(await screen.findAllByText('Sola lettura')).not.toHaveLength(0);
    expect(screen.getByText('Conoscenza del modello: no')).toBeInTheDocument();
    expect(screen.queryByRole('switch')).toBeNull();
  });

  it('shows the session value in the chat and the owner changes it with a PATCH', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: withMessages([answer()], makeSession({ model_knowledge: false })),
    });
    const chip = await screen.findByRole('button', { name: 'Conoscenza del modello: no' });
    await user.click(chip);
    await user.click(within(await screen.findByRole('dialog')).getByRole('switch'));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        model_knowledge: true,
      }),
    );
    expect(
      await screen.findByRole('button', { name: 'Conoscenza del modello: sì' }),
    ).toBeInTheDocument();
  });

  it('is read-only for someone who is not the owner', async () => {
    const { user } = renderSessions('/sessioni/s1', {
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
    await user.click(await screen.findByRole('button', { name: 'Conoscenza del modello: sì' }));
    const popover = within(await screen.findByRole('dialog'));
    expect(popover.queryByRole('switch')).toBeNull();
    expect(popover.getByText(/Solo chi ha creato la sessione/)).toBeInTheDocument();
  });

  it('treats a session without the field as "sì"', async () => {
    renderSessions('/sessioni/s1', { backend: withMessages([answer()]) });
    expect(
      await screen.findByRole('button', { name: 'Conoscenza del modello: sì' }),
    ).toBeInTheDocument();
  });
});

describe('grounding label', () => {
  it.each([
    ['none', true, 'SENZA FONTI · CONOSCENZA DEL MODELLO'],
    ['none', false, 'SENZA FONTI'],
    ['partial', true, 'FONTI PARZIALI'],
  ] as const)('grounding %s with model knowledge %s reads "%s"', async (grounding, mk, text) => {
    renderSessions('/sessioni/s1', {
      backend: withMessages([answer({ grounding, model_knowledge: mk })]),
    });
    const article = await screen.findByRole('article', { name: 'Risposta' });
    const tag = within(article).getByText(text, { exact: true });
    expect(tag).toBeInTheDocument();
    expect(tag).toHaveAttribute('title');
  });

  it('shows nothing for sourced, null and missing grounding', async () => {
    renderSessions('/sessioni/s1', {
      backend: withMessages([
        answer({ id: 'a1', grounding: 'sourced' }),
        answer({ id: 'a2', seq: 3, grounding: null }),
        answer({ id: 'a3', seq: 4 }),
      ]),
    });
    await screen.findAllByRole('article', { name: 'Risposta' });
    expect(screen.queryByText(/SENZA FONTI|FONTI PARZIALI/)).toBeNull();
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
    const { user } = renderSessions('/sessioni/s1', { backend: data });
    const up = await screen.findByRole('button', { name: 'Risposta utile' });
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
    const { user } = renderSessions('/sessioni/s1', { backend: data });
    await user.click(await screen.findByRole('button', { name: 'Risposta non utile' }));
    const panel = within(await screen.findByRole('dialog', { name: /Perché la risposta/ }));
    expect(panel.getAllByRole('checkbox').map((c) => c.closest('label')?.textContent)).toEqual([
      'Fonte sbagliata',
      'Fonte mancante',
      'Inventato',
      'Incompleto',
      'Altro',
    ]);
    expect(panel.queryByRole('button', { name: 'Rimuovi' })).toBeNull();
    await user.click(panel.getByRole('checkbox', { name: 'Inventato' }));
    await user.click(panel.getByRole('checkbox', { name: 'Fonte mancante' }));
    await user.type(panel.getByRole('textbox', { name: /Nota/ }), 'Manca il passo 3');
    await user.click(panel.getByRole('button', { name: 'Salva' }));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]?.body).toEqual({
      rating: 'down',
      reasons: ['invented', 'missing_source'],
      note: 'Manca il passo 3',
    });
    const down = screen.getByRole('button', { name: 'Risposta non utile' });
    await waitFor(() => expect(down).toHaveAttribute('aria-pressed', 'true'));

    await user.click(down);
    const again = within(await screen.findByRole('dialog', { name: /Perché la risposta/ }));
    expect(again.getByRole('checkbox', { name: 'Inventato' })).toBeChecked();
    await user.click(again.getByRole('button', { name: 'Rimuovi' }));
    await waitFor(() => expect(calls.at(-1)?.method).toBe('DELETE'));
    await waitFor(() => expect(down).toHaveAttribute('aria-pressed', 'false'));
  });

  it('goes back to the previous state when the server refuses', async () => {
    const data = withMessages([answer()]);
    mockFeedback(data.messages, { fail: true });
    const { user } = renderSessions('/sessioni/s1', { backend: data });
    const up = await screen.findByRole('button', { name: 'Risposta utile' });
    await user.click(up);
    expect(await screen.findByText(/Non sono riuscito a salvare il riscontro/)).toBeInTheDocument();
    await waitFor(() => expect(up).toHaveAttribute('aria-pressed', 'false'));
  });

  it("shows the counts when the server sends them and the caller's own choice", async () => {
    renderSessions('/sessioni/s1', {
      backend: withMessages([
        answer({
          feedback_summary: { up: 3, down: 1 },
          my_feedback: { rating: 'up', reasons: [], note: null },
        }),
      ]),
    });
    expect(await screen.findByText('3 utili · 1 non utili')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Risposta utile' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('is not offered on withheld, unfinished or question messages', async () => {
    renderSessions('/sessioni/s1', {
      backend: withMessages([
        answer({ id: 'a1', redacted: true, content: '' }),
        answer({ id: 'a2', seq: 3, status: 'error', content: 'x' }),
      ]),
    });
    await screen.findAllByRole('article', { name: 'Risposta' });
    expect(screen.queryByRole('button', { name: 'Risposta utile' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Risposta non utile' })).toBeNull();
  });

  it('offers the same actions in the message menu, by right click and Shift+F10', async () => {
    const data = withMessages([answer({ my_feedback: { rating: 'up', reasons: [], note: null } })]);
    const calls = mockFeedback(data.messages);
    const { user } = renderSessions('/sessioni/s1', { backend: data });
    const article = await screen.findByRole('article', { name: 'Risposta' });
    await user.pointer({ keys: '[MouseRight]', target: article });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul messaggio' });
    const labels = within(menu)
      .getAllByRole('menuitem')
      .map((i) => i.firstElementChild?.textContent);
    expect(labels).toEqual([
      'Copia il testo',
      'Mostra il contesto',
      'Esporta risposta…',
      'Segna come utile',
      'Segna come non utile…',
      'Rimuovi il riscontro',
      'Rigenera',
      'Confronta con…',
    ]);
    await user.click(within(menu).getByRole('menuitem', { name: 'Rimuovi il riscontro' }));
    await waitFor(() => expect(calls[0]?.method).toBe('DELETE'));

    article.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Segna come non utile…' }));
    expect(await screen.findByRole('dialog', { name: /Perché la risposta/ })).toBeInTheDocument();
  });
});
