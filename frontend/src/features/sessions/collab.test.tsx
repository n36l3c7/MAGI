import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody, makeMe } from '../../test/fixtures';
import {
  frame,
  makeMessage,
  makeSession,
  ME,
  OTHER_USER,
  type Backend,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { DRAFT_MAX_LENGTH } from './limits';
import { DRAFT_DEBOUNCE_MS } from './useDraftSync';

const BRUNO = { user_id: OTHER_USER, display_name: 'Bruno Verdi' };

const presence = (level: 'owner' | 'write' | 'read', others = true) =>
  frame('presence', {
    participants: [
      { user_id: ME.id, display_name: ME.display_name, level },
      ...(others ? [{ ...BRUNO, level: 'owner' }] : []),
    ],
  });
const floorOf = (holder: 'bruno' | 'me' | null) =>
  frame('floor', {
    holder_id: holder === 'bruno' ? OTHER_USER : holder === 'me' ? ME.id : null,
    holder_display_name:
      holder === 'bruno' ? 'Bruno Verdi' : holder === 'me' ? ME.display_name : null,
    expires_at: holder ? '2026-12-21T10:00:30Z' : null,
  });
const draftOf = (text: string) => frame('draft', { author_id: OTHER_USER, text });

/** Someone else's session that I may read or write. */
function theirs(level: 'read' | 'write', frames: string[] = []): Partial<Backend> {
  return {
    sessions: [
      makeSession({
        owned: false,
        owner_id: OTHER_USER,
        owner_display_name: 'Bruno Verdi',
        visibility: 'shared',
        team_access: level,
        my_level: level,
      }),
    ],
    messages: {
      s1: [
        makeMessage({
          id: 'u1',
          seq: 1,
          author_id: OTHER_USER,
          author_display_name: 'Bruno Verdi',
        }),
      ],
    },
    eventsInitial: { s1: [presence(level), floorOf(null), ...frames] },
  };
}

const calls = (backend: Backend, method: string, suffix: string) =>
  backend.calls.filter((c) => c.method === method && c.path.endsWith(suffix));

describe('read level', () => {
  it('has no input area, says so, and shows the live draft of whoever writes', async () => {
    const { backend } = renderSessions('/sessioni/s1', {
      backend: theirs('read', [floorOf('bruno'), draftOf('Sto controllando il log')]),
    });
    expect(await screen.findByText('Sola lettura')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Invia' })).not.toBeInTheDocument();

    const draft = await screen.findByRole('group', { name: 'Bruno Verdi sta scrivendo' });
    expect(draft).toHaveTextContent('Sto controllando il log');
    // The polite region names the writer; the draft text itself is outside any live region.
    const status = screen
      .getAllByRole('status')
      .find((n) => n.textContent === 'Bruno Verdi sta scrivendo');
    expect(status).toHaveAttribute('aria-live', 'polite');
    expect(draft.closest('[aria-live]')).toBeNull();

    backend.emit('s1', 'draft', { author_id: OTHER_USER, text: 'Sto controllando il log di ieri' });
    await waitFor(() => expect(draft).toHaveTextContent('log di ieri'));

    backend.emit('s1', 'floor', { holder_id: null, holder_display_name: null, expires_at: null });
    await waitFor(() =>
      expect(
        screen.queryByRole('group', { name: 'Bruno Verdi sta scrivendo' }),
      ).not.toBeInTheDocument(),
    );
    expect(calls(backend, 'PUT', '/draft')).toHaveLength(0);
  });

  it('shows my level and who is connected, as text', async () => {
    renderSessions('/sessioni/s1', { backend: theirs('read') });
    expect(await screen.findByText('Il tuo livello: lettura')).toBeInTheDocument();
    const people = await screen.findByRole('list', { name: 'Partecipanti connessi' });
    expect(within(people).getByText('Bruno Verdi, autore')).toBeInTheDocument();
    expect(within(people).getByText('Alice Rossi, lettura')).toBeInTheDocument();
    expect(screen.getByText('2 connessi')).toBeInTheDocument();
  });
});

describe('write level and the floor', () => {
  it('is blocked while someone else holds the floor, shows their draft, and unblocks on the floor event', async () => {
    const { backend } = renderSessions('/sessioni/s1', {
      backend: theirs('write', [floorOf('bruno'), draftOf('Dammi un secondo')]),
    });
    const box = await screen.findByLabelText('La tua domanda');
    await waitFor(() => expect(box).toBeDisabled());
    expect(await screen.findByText('Bruno Verdi ha la parola')).toBeInTheDocument();
    expect(
      await screen.findByRole('group', { name: 'Bruno Verdi sta scrivendo' }),
    ).toHaveTextContent('Dammi un secondo');
    // Only the owner can take the floor.
    expect(screen.queryByRole('button', { name: 'Prendi la parola' })).not.toBeInTheDocument();

    backend.emit('s1', 'floor', { holder_id: null, holder_display_name: null, expires_at: null });
    await waitFor(() => expect(box).toBeEnabled());
    expect(screen.queryByText('Bruno Verdi ha la parola')).not.toBeInTheDocument();
  });

  it('keeps the typed text when a send is refused with 409 floor_taken, and shows who has the floor', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { ...theirs('write'), stream: null },
    });
    server.use(
      http.post('/api/v1/sessions/s1/messages', () =>
        HttpResponse.json(
          {
            detail: {
              code: 'floor_taken',
              message: 'm',
              holder_id: OTHER_USER,
              holder_display_name: 'Bruno Verdi',
            },
          },
          { status: 409 },
        ),
      ),
    );
    const box = await screen.findByLabelText('La tua domanda');
    await user.type(box, 'La mia domanda');
    await user.keyboard('{Enter}');
    expect(await screen.findByText('Bruno Verdi ha la parola')).toBeInTheDocument();
    expect(screen.getByText(/Qualcun altro ha la parola/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('La tua domanda')).toBeDisabled());
    expect(screen.getByLabelText('La tua domanda')).toHaveValue('La mia domanda');
  });

  it('keeps the typed text when the draft is refused with 409 floor_taken', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: theirs('write') });
    server.use(
      http.put('/api/v1/sessions/s1/draft', () =>
        HttpResponse.json(
          {
            detail: {
              code: 'floor_taken',
              message: 'm',
              holder_id: OTHER_USER,
              holder_display_name: 'Bruno Verdi',
            },
          },
          { status: 409 },
        ),
      ),
    );
    await user.type(await screen.findByLabelText('La tua domanda'), 'Testo mio');
    expect(await screen.findByText('Bruno Verdi ha la parola')).toBeInTheDocument();
    expect(screen.getByLabelText('La tua domanda')).toHaveValue('Testo mio');
    expect(screen.getByLabelText('La tua domanda')).toBeDisabled();
  });

  it('lets the owner take the floor back', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession({ team_access: 'write', visibility: 'shared' })],
        eventsInitial: { s1: [presence('owner'), floorOf('bruno'), draftOf('Sto scrivendo')] },
      },
    });
    const box = await screen.findByLabelText('La tua domanda');
    await waitFor(() => expect(box).toBeDisabled());
    await user.click(await screen.findByRole('button', { name: 'Prendi la parola' }));
    await waitFor(() => expect(calls(backend, 'POST', '/floor/take')).toHaveLength(1));
    backend.emit('s1', 'floor', {
      holder_id: ME.id,
      holder_display_name: ME.display_name,
      expires_at: '2026-12-21T10:00:30Z',
    });
    await waitFor(() => expect(box).toBeEnabled());
    expect(screen.queryByRole('button', { name: 'Prendi la parola' })).not.toBeInTheDocument();
  });

  it('shares the draft after a pause (one PUT for a burst of typing) and clears it with DELETE', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', { backend: theirs('write') });
    const box = await screen.findByLabelText('La tua domanda');
    expect(screen.getByText(/Gli altri partecipanti vedono ciò che scrivi/)).toBeInTheDocument();
    await user.type(box, 'ciao a tutti');
    expect(calls(backend, 'PUT', '/draft')).toHaveLength(0);
    await waitFor(() => expect(calls(backend, 'PUT', '/draft')).toHaveLength(1));
    expect(calls(backend, 'PUT', '/draft')[0]?.body).toEqual({ text: 'ciao a tutti' });

    await user.clear(box);
    await waitFor(() => expect(calls(backend, 'DELETE', '/draft')).toHaveLength(1));
    expect(calls(backend, 'PUT', '/draft')).toHaveLength(1);
  });

  it('does not share a draft longer than the draft cap, and never truncates it', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', { backend: theirs('write') });
    const box = await screen.findByLabelText('La tua domanda');
    await user.click(box);
    await user.paste('x'.repeat(DRAFT_MAX_LENGTH));
    await waitFor(() => expect(calls(backend, 'PUT', '/draft')).toHaveLength(1));
    expect(calls(backend, 'PUT', '/draft')[0]?.body).toEqual({
      text: 'x'.repeat(DRAFT_MAX_LENGTH),
    });

    await user.paste('y');
    await new Promise((resolve) => setTimeout(resolve, DRAFT_DEBOUNCE_MS * 2));
    expect(calls(backend, 'PUT', '/draft')).toHaveLength(1);
    expect(box).toHaveValue(`${'x'.repeat(DRAFT_MAX_LENGTH)}y`);

    // Clearing still releases the floor.
    await user.clear(box);
    await waitFor(() => expect(calls(backend, 'DELETE', '/draft')).toHaveLength(1));
  });

  it('does not clear the draft on send: the answer releases the floor', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('write'),
        stream: { frames: [frame('phase', { phase: 'balthasar' })], hang: true },
      },
    });
    await user.type(await screen.findByLabelText('La tua domanda'), 'Domanda');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(calls(backend, 'POST', '/messages')).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 450));
    expect(calls(backend, 'DELETE', '/draft')).toHaveLength(0);
    expect(calls(backend, 'PUT', '/draft')).toHaveLength(0);
  });

  it('a read-only refusal on send is explained', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: theirs('write') });
    server.use(
      http.post('/api/v1/sessions/s1/messages', () =>
        HttpResponse.json(errorBody('session_read_only'), { status: 403 }),
      ),
    );
    await user.type(await screen.findByLabelText('La tua domanda'), 'Domanda');
    await user.keyboard('{Enter}');
    expect(await screen.findByText(/sola lettura: non puoi fare domande/)).toBeInTheDocument();
  });
});

describe('the live answer for everybody', () => {
  const started = frame('answer.started', { message_id: 'a9', asker_id: OTHER_USER });

  it('shows the answer of someone else’s question from /events, with phases and chips on the saved copy', async () => {
    const { backend } = renderSessions('/sessioni/s1', {
      backend: theirs('write', [floorOf('bruno')]),
    });
    await screen.findByLabelText('La tua domanda');
    backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: OTHER_USER });
    backend.emit('s1', 'answer.phase', { message_id: 'a9', phase: 'melchior', warnings: [] });
    backend.emit('s1', 'answer.phase', { message_id: 'a9', phase: 'balthasar' });
    backend.emit('s1', 'answer.delta', { message_id: 'a9', text: 'Isola l’host ' });
    backend.emit('s1', 'answer.delta', { message_id: 'a9', text: 'come nel runbook [S1].' });

    const live = await screen.findByTestId('live-answer');
    await waitFor(() => expect(live).toHaveTextContent('Isola l’host come nel runbook [S1].'));
    const phases = screen.getByRole('list', { name: 'Fasi della risposta' });
    expect(
      within(phases)
        .getAllByRole('listitem')
        .map((li) => li.getAttribute('data-state')),
    ).toEqual(['done', 'done', 'active']);
    // The field is closed for everyone while it arrives, and there is no Stop for a bystander.
    expect(screen.getByLabelText('La tua domanda')).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Interrompi' })).not.toBeInTheDocument();

    // The saved copy replaces the live one, with its chips.
    backend.messages['s1'] = [
      ...(backend.messages['s1'] ?? []),
      makeMessage({
        id: 'a9',
        seq: 2,
        role: 'assistant',
        content: 'Isola l’host come nel runbook [S1].',
        citations: [
          { label: 'S1', document_id: 'd1', version: 2, title: 'Runbook', heading_path: '' },
        ],
      }),
    ];
    backend.emit('s1', 'answer.done', { message_id: 'a9', status: 'complete' });
    // The floor is released when the answer ends.
    backend.emit('s1', 'floor', { holder_id: null, holder_display_name: null, expires_at: null });
    expect(await screen.findByRole('button', { name: 'Fonte S1: Runbook' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('La tua domanda')).toBeEnabled());
  });

  it('withholds an answer built from sources I cannot read: placeholder, never any text', async () => {
    const { backend } = renderSessions('/sessioni/s1', { backend: theirs('write') });
    await screen.findByLabelText('La tua domanda');
    backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: OTHER_USER });
    backend.emit('s1', 'answer.withheld', { message_id: 'a9' });
    expect(
      await screen.findByText('Risposta non visibile: usa fonti a cui non hai accesso.'),
    ).toBeInTheDocument();
    // Whatever follows is not shown.
    backend.emit('s1', 'answer.delta', { message_id: 'a9', text: 'SEGRETO' });
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(screen.queryByText(/SEGRETO/)).not.toBeInTheDocument();
    expect(screen.getByTestId('live-answer')).toBeEmptyDOMElement();
  });

  it('a redacted saved answer shows the same placeholder', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('read'),
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: '', redacted: true }),
          ],
        },
      },
    });
    expect(
      await screen.findByText('Risposta non visibile: usa fonti a cui non hai accesso.'),
    ).toBeInTheDocument();
  });

  it('joins an answer in progress with a snapshot and goes on from there', async () => {
    const { backend } = renderSessions('/sessioni/s1', {
      backend: theirs('read', [
        started,
        frame('answer.snapshot', {
          message_id: 'a9',
          asker_id: OTHER_USER,
          phase: 'balthasar',
          text: 'Prima parte, ',
        }),
      ]),
    });
    const live = await screen.findByTestId('live-answer');
    await waitFor(() => expect(live).toHaveTextContent('Prima parte,'));
    backend.emit('s1', 'answer.delta', { message_id: 'a9', text: 'seconda parte.' });
    await waitFor(() => expect(live).toHaveTextContent('Prima parte, seconda parte.'));
    const phases = screen.getByRole('list', { name: 'Fasi della risposta' });
    expect(
      within(phases)
        .getAllByRole('listitem')
        .map((li) => li.getAttribute('data-state')),
    ).toEqual(['done', 'done', 'active']);
  });

  it('shows who asked each question of a shared session, my own as "Tu"', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('write'),
        messages: {
          s1: [
            makeMessage({
              id: 'u1',
              seq: 1,
              content: 'Domanda di Bruno',
              author_id: OTHER_USER,
              author_display_name: 'Bruno Verdi',
            }),
            makeMessage({
              id: 'u2',
              seq: 2,
              content: 'Domanda mia',
              author_id: ME.id,
              author_display_name: ME.display_name,
            }),
          ],
        },
      },
    });
    const thread = await screen.findByRole('region', { name: 'Conversazione' });
    expect(within(thread).getByRole('heading', { name: 'Bruno Verdi' })).toBeInTheDocument();
    expect(within(thread).getByRole('heading', { name: 'Tu' })).toBeInTheDocument();
  });

  it('keeps plain "Tu" when I am alone in my own session', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({
              id: 'u1',
              seq: 1,
              author_id: ME.id,
              author_display_name: ME.display_name,
            }),
          ],
        },
      },
    });
    const thread = await screen.findByRole('region', { name: 'Conversazione' });
    expect(await within(thread).findByRole('heading', { name: 'Tu' })).toBeInTheDocument();
  });
});

describe('stopping an answer', () => {
  it('lets the owner stop an answer someone else asked, through the stop endpoint', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession({ team_access: 'write', visibility: 'shared' })],
        eventsInitial: { s1: [presence('owner'), floorOf(null)] },
      },
    });
    await screen.findByLabelText('La tua domanda');
    backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: OTHER_USER });
    backend.emit('s1', 'answer.delta', { message_id: 'a9', text: 'Sto rispondendo' });
    await user.click(await screen.findByRole('button', { name: 'Interrompi' }));
    await waitFor(() => expect(calls(backend, 'POST', '/messages/a9/stop')).toHaveLength(1));
  });

  it('the asker stops her own answer through the endpoint and keeps the partial text', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('write'),
        stream: {
          frames: [frame('phase', { phase: 'balthasar' }), frame('delta', { text: 'Parziale' })],
          hang: true,
          saved: { content: 'Parziale', status: 'cancelled' },
        },
      },
    });
    await user.type(await screen.findByLabelText('La tua domanda'), 'Domanda');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(screen.getByTestId('live-answer')).toHaveTextContent('Parziale'));
    await user.click(screen.getByRole('button', { name: 'Interrompi' }));
    await waitFor(() => expect(calls(backend, 'POST', '/stop')).toHaveLength(1));
    expect(await screen.findByText('Risposta interrotta')).toBeInTheDocument();
  });

  it('does not stop the answer when leaving the page', async () => {
    const { user, backend, unmount } = renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('write'),
        stream: { frames: [frame('phase', { phase: 'balthasar' })], hang: true },
      },
    });
    await user.type(await screen.findByLabelText('La tua domanda'), 'Domanda');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(calls(backend, 'POST', '/messages')).toHaveLength(1));
    unmount();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls(backend, 'POST', '/stop')).toHaveLength(0);
  });
});

describe('losing access', () => {
  it('leaves the chat with a clear message on the revoked event', async () => {
    const { backend } = renderSessions('/sessioni/s1', { backend: theirs('read') });
    await screen.findByText('Sola lettura');
    backend.emit('s1', 'revoked', {});
    expect(
      await screen.findByRole('heading', {
        name: 'Il tuo accesso a questa sessione è stato revocato',
        level: 2,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Non hai più accesso a questa sessione/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Torna alle sessioni' })).toBeInTheDocument();
    expect(screen.queryByText('Sola lettura')).not.toBeInTheDocument();
  });

  it('does the same when the channel itself is refused', async () => {
    renderSessions('/sessioni/s1', {
      backend: { ...theirs('read'), eventsDenied: { s1: 403 } },
    });
    expect(
      await screen.findByRole('heading', {
        name: 'Il tuo accesso a questa sessione è stato revocato',
        level: 2,
      }),
    ).toBeInTheDocument();
  });
});

describe('a question refused for lost access', () => {
  it('shows the revoked screen with a way back', async () => {
    const { backend } = renderSessions('/sessioni/s1', { backend: theirs('write') });
    await screen.findByLabelText('La tua domanda');
    const asker = makeMe().user.id;
    backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: asker });
    backend.emit('s1', 'answer.error', { message_id: 'a9', code: 'access_revoked' });
    expect(
      await screen.findByRole('heading', {
        name: 'Il tuo accesso a questa sessione è stato revocato',
        level: 2,
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Torna alle sessioni' })).toBeInTheDocument();
  });

  it('writes a search warning in Italian, not as the server sends it', async () => {
    const { backend } = renderSessions('/sessioni/s1', { backend: theirs('read') });
    await screen.findByText('Sola lettura');
    backend.emit('s1', 'answer.started', { message_id: 'a9', asker_id: OTHER_USER });
    backend.emit('s1', 'answer.phase', {
      message_id: 'a9',
      phase: 'melchior',
      warnings: [{ code: 'semantic_unavailable', message: 'Search by meaning is unavailable' }],
    });
    expect(
      await screen.findByText(/La ricerca per significato non è disponibile/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Search by meaning/)).not.toBeInTheDocument();
  });
});

describe('typing is not announced', () => {
  it('does not put the draft text into a live region', async () => {
    renderSessions('/sessioni/s1', {
      backend: theirs('write', [floorOf('bruno'), draftOf('testo che cambia')]),
    });
    const draft = await screen.findByRole('group', { name: 'Bruno Verdi sta scrivendo' });
    expect(draft.closest('[aria-live]')).toBeNull();
    expect(draft.querySelector('[aria-live]')).toBeNull();
    fireEvent.focus(screen.getByLabelText('La tua domanda'));
  });
});

describe('joining while an answer is being written', () => {
  const asker = { id: OTHER_USER, display_name: 'Bruno Verdi' };
  const phases = [
    { phase: 'melchior', warnings: ['Ricerca solo testuale'] },
    { phase: 'at_field', excluded: [{ id: 'c9', name: 'Incidenti' }] },
    { phase: 'balthasar', retrieved_count: 2 },
  ];
  const question = (name: string) =>
    makeMessage({
      id: 'u1',
      seq: 1,
      content: 'Domanda in corso',
      author_id: OTHER_USER,
      author_display_name: name,
      asked_by: { id: OTHER_USER, display_name: name, deleted: false },
    });
  const states = () =>
    within(screen.getByRole('list', { name: 'Fasi della risposta' }))
      .getAllByRole('listitem')
      .map((li) => li.getAttribute('data-state'));

  it('shows every phase so far, the exclusion, the text and who asked', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('read', [
          frame('answer.snapshot', {
            message_id: 'a9',
            asker_id: OTHER_USER,
            asked_by: asker,
            phase: 'balthasar',
            phases,
            retrieved_count: 2,
            text: 'Testo scritto finora',
          }),
        ]),
        messages: { s1: [question('Bruno Verdi')] },
      },
    });
    const live = await screen.findByTestId('live-answer');
    await waitFor(() => expect(live).toHaveTextContent('Testo scritto finora'));
    const thread = screen.getByRole('region', { name: 'Conversazione' });
    expect(within(thread).getByRole('heading', { name: 'Bruno Verdi' })).toBeInTheDocument();
    expect(states()).toEqual(['done', 'done', 'active']);
    expect(within(thread).getByText('2 passaggi')).toBeInTheDocument();
    expect(within(thread).getByText('1 esclusa')).toBeInTheDocument();
    expect(within(thread).getByText(/Incidenti/)).toBeInTheDocument();
    expect(within(thread).getByText('Ricerca solo testuale')).toBeInTheDocument();
  });

  it('shows a withheld answer with its phases, and no text or count', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('read', [
          frame('answer.withheld', {
            message_id: 'a9',
            asker_id: OTHER_USER,
            asked_by: asker,
            phase: 'balthasar',
            phases: [phases[0], phases[1], { phase: 'balthasar' }],
          }),
        ]),
        messages: { s1: [question('Bruno Verdi')] },
      },
    });
    const thread = await screen.findByRole('region', { name: 'Conversazione' });
    await waitFor(() => expect(states()).toEqual(['done', 'done', 'active']));
    expect(within(thread).getByText('1 esclusa')).toBeInTheDocument();
    expect(within(thread).getByText(/Incidenti/)).toBeInTheDocument();
    expect(within(thread).queryByText(/passagg/)).toBeNull();
    expect(screen.getByTestId('live-answer')).toBeEmptyDOMElement();
  });

  it('writes a deleted account as "Utente eliminato"', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        ...theirs('read'),
        messages: {
          s1: [
            {
              ...question('Deleted user'),
              author_deleted: true,
              asked_by: { id: OTHER_USER, display_name: 'Deleted user', deleted: true },
            },
          ],
        },
      },
    });
    const thread = await screen.findByRole('region', { name: 'Conversazione' });
    expect(
      await within(thread).findByRole('heading', { name: 'Utente eliminato' }),
    ).toBeInTheDocument();
  });
});
