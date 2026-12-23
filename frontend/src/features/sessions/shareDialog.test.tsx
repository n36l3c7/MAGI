import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import { frame, makeMessage, makeSession, OTHER_USER } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { chooseOption } from '../../test/select';

const CARLA = '44444444-4444-4444-8444-444444444444';
const candidates = [
  { id: OTHER_USER, display_name: 'Bruno Verdi' },
  { id: CARLA, display_name: 'Carla Neri' },
];

const freshMessages = () => ({
  s1: [
    makeMessage({ id: 'u1', seq: 1, content: 'Domanda' }),
    makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: 'Risposta' }),
  ],
});

async function openDialog(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Condividi' }));
  return screen.findByRole('dialog', { name: 'Condividi la sessione' });
}

const patches = (backend: ReturnType<typeof renderSessions>['backend']) =>
  backend.calls.filter((c) => c.method === 'PATCH');

describe('share dialog', () => {
  it('sets the access of the whole team', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    const dialog = await openDialog(user);
    const select = within(dialog).getByLabelText('Accesso del team');
    expect(select).toHaveValue('none');
    await chooseOption(user, select, 'read');
    await waitFor(() => expect(patches(backend)[0]?.body).toEqual({ team_access: 'read' }));
    await waitFor(() =>
      expect(within(dialog).getByLabelText('Accesso del team')).toHaveValue('read'),
    );
    await chooseOption(user, within(dialog).getByLabelText('Accesso del team'), 'write');
    await waitFor(() => expect(patches(backend)[1]?.body).toEqual({ team_access: 'write' }));
  });

  it('adds a person with a level, changes it, and removes them', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    const dialog = await openDialog(user);
    expect(
      await within(dialog).findByText('Nessuna persona è stata aggiunta.'),
    ).toBeInTheDocument();

    // Search narrows the candidates.
    await user.type(within(dialog).getByLabelText('Cerca per nome'), 'carla');
    await waitFor(() =>
      expect(within(dialog).queryByRole('button', { name: 'Aggiungi Bruno Verdi' })).toBeNull(),
    );
    await chooseOption(user, within(dialog).getByLabelText('Livello da assegnare'), 'write');
    await user.click(await within(dialog).findByRole('button', { name: 'Aggiungi Carla Neri' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PUT')?.body).toEqual({ level: 'write' }),
    );
    const level = await within(dialog).findByLabelText('Livello di Carla Neri');
    expect(level).toHaveValue('write');
    // She is no longer offered as a candidate.
    await waitFor(() =>
      expect(within(dialog).queryByRole('button', { name: 'Aggiungi Carla Neri' })).toBeNull(),
    );

    await chooseOption(user, level, 'read');
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.method === 'PUT')[1]?.body).toEqual({ level: 'read' }),
    );
    await waitFor(() =>
      expect(within(dialog).getByLabelText('Livello di Carla Neri')).toHaveValue('read'),
    );

    await user.click(within(dialog).getByRole('button', { name: 'Rimuovi Carla Neri' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
    expect(
      await within(dialog).findByText('Nessuna persona è stata aggiunta.'),
    ).toBeInTheDocument();
  });

  it('asks for acknowledgement when personal sources were used, explaining what readers see, then re-sends with the flag', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    let attempts = 0;
    const bodies: unknown[] = [];
    server.use(
      http.patch('/api/v1/sessions/s1', async ({ request }) => {
        const body = (await request.json()) as { acknowledge_personal_sources?: boolean };
        bodies.push(body);
        attempts += 1;
        if (!body.acknowledge_personal_sources) {
          return HttpResponse.json(
            {
              detail: {
                code: 'personal_sources_require_acknowledgement',
                message: 'm',
                personal_sources: 2,
              },
            },
            { status: 409 },
          );
        }
        backend.sessions[0]!.visibility = 'shared';
        backend.sessions[0]!.team_access = 'read';
        return HttpResponse.json(backend.sessions[0]);
      }),
    );
    const dialog = await openDialog(user);
    await chooseOption(user, within(dialog).getByLabelText('Accesso del team'), 'read');
    const ack = await screen.findByRole('dialog', {
      name: 'Condividere anche le fonti personali?',
    });
    expect(within(ack).getByText('Documenti personali coinvolti: 2.')).toBeInTheDocument();
    expect(
      within(ack).getByText(/non potrà aprire i tuoi documenti personali/),
    ).toBeInTheDocument();
    expect(within(ack).getByText(/comunque riportare parti/)).toBeInTheDocument();
    expect(attempts).toBe(1);

    await user.click(within(ack).getByRole('button', { name: 'Condividi comunque' }));
    await waitFor(() => expect(attempts).toBe(2));
    expect(bodies).toEqual([
      { team_access: 'read' },
      { team_access: 'read', acknowledge_personal_sources: true },
    ]);
    const back = await screen.findByRole('dialog', { name: 'Condividi la sessione' });
    expect(within(back).getByLabelText('Accesso del team')).toHaveValue('read');
    expect(
      screen.queryByRole('dialog', { name: 'Condividere anche le fonti personali?' }),
    ).not.toBeInTheDocument();
  });

  it('acknowledgement also applies to the first person added, and cancelling changes nothing', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    server.use(
      http.put('/api/v1/sessions/s1/members/:user', () =>
        HttpResponse.json(errorBody('personal_sources_require_acknowledgement'), { status: 409 }),
      ),
    );
    const dialog = await openDialog(user);
    await user.click(await within(dialog).findByRole('button', { name: 'Aggiungi Bruno Verdi' }));
    const ack = await screen.findByRole('dialog', {
      name: 'Condividere anche le fonti personali?',
    });
    await user.click(within(ack).getByRole('button', { name: 'Annulla' }));
    const back = await screen.findByRole('dialog', { name: 'Condividi la sessione' });
    expect(within(back).getByText('Nessuna persona è stata aggiunta.')).toBeInTheDocument();
    expect(backend.members['s1'] ?? []).toHaveLength(0);
  });

  it('cancelling the acknowledgement leaves the session private', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('personal_sources_require_acknowledgement'), { status: 409 }),
      ),
    );
    const dialog = await openDialog(user);
    await chooseOption(user, within(dialog).getByLabelText('Accesso del team'), 'write');
    const ack = await screen.findByRole('dialog', {
      name: 'Condividere anche le fonti personali?',
    });
    await user.click(within(ack).getByRole('button', { name: 'Annulla' }));
    const back = await screen.findByRole('dialog', { name: 'Condividi la sessione' });
    expect(within(back).getByLabelText('Accesso del team')).toHaveValue('none');
  });

  it('shows the server refusal while an answer is streaming (409 stream_in_progress)', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('stream_in_progress'), { status: 409 }),
      ),
    );
    const dialog = await openDialog(user);
    await chooseOption(user, within(dialog).getByLabelText('Accesso del team'), 'read');
    expect(await within(dialog).findByText(/sta già arrivando una risposta/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Accesso del team')).toHaveValue('none');
  });

  it('blocks the share button locally while an answer arrives, and says why', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        messages: freshMessages(),
        stream: { frames: [frame('phase', { phase: 'balthasar' })], hang: true },
      },
    });
    await user.type(await screen.findByLabelText('La tua domanda'), 'Domanda{Enter}');
    const button = screen.getByRole('button', { name: 'Condividi' });
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'));
    expect(
      screen.getByText(/Non puoi cambiare la condivisione mentre arriva una risposta/),
    ).toBeInTheDocument();
  });

  it('is reachable by keyboard: focus enters the dialog and Escape returns it to the button', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    const opener = await screen.findByRole('button', { name: 'Condividi' });
    await user.click(opener);
    const dialog = await screen.findByRole('dialog', { name: 'Condividi la sessione' });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(opener).toHaveFocus();
  });

  it('is not offered to people who do not own the session', async () => {
    renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession({ owned: false, owner_id: OTHER_USER, my_level: 'write' })],
      },
    });
    await screen.findByText('Il tuo livello: scrittura');
    expect(screen.queryByRole('button', { name: 'Condividi' })).not.toBeInTheDocument();
  });
});

describe('files that become visible with the first share', () => {
  const withFiles = () => ({
    messages: freshMessages(),
    candidates,
    sessions: [makeSession({ attachment_count: 3, attachment_inactive_count: 1 })],
  });

  it('warns with the counts before the change, and cancelling sends nothing', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', { backend: withFiles() });
    const dialog = await openDialog(user);
    const team = () => screen.getByRole('combobox', { name: /Accesso del team/ });
    await chooseOption(
      user,
      within(dialog).getByRole('combobox', { name: /Accesso del team/ }),
      'read',
    );
    let warning = await screen.findByRole('dialog', { name: 'Condividere anche gli allegati?' });
    expect(within(warning).getByText(/^3 allegati/)).toBeInTheDocument();
    expect(within(warning).getByText(/versioni non attive delle domande: 1/)).toBeInTheDocument();
    await user.click(within(warning).getByRole('button', { name: 'Annulla' }));
    expect(patches(backend)).toHaveLength(0);
    await chooseOption(user, team(), 'read');
    warning = await screen.findByRole('dialog', { name: 'Condividere anche gli allegati?' });
    await user.click(within(warning).getByRole('button', { name: 'Condividi comunque' }));
    await waitFor(() => expect(patches(backend)).toHaveLength(1));
  });

  it('warns before the first person is added', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', { backend: withFiles() });
    const dialog = await openDialog(user);
    await user.click(await within(dialog).findByRole('button', { name: 'Aggiungi Bruno Verdi' }));
    await screen.findByRole('dialog', { name: 'Condividere anche gli allegati?' });
    expect(backend.calls.filter((c) => c.method === 'PUT')).toHaveLength(0);
  });
});
