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
    makeMessage({ id: 'u1', seq: 1, content: 'Question' }),
    makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: 'Answer' }),
  ],
});

async function openDialog(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Share' }));
  return screen.findByRole('dialog', { name: 'Share session' });
}

const patches = (backend: ReturnType<typeof renderSessions>['backend']) =>
  backend.calls.filter((c) => c.method === 'PATCH');

describe('share dialog', () => {
  it('sets the access of the whole team', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    const dialog = await openDialog(user);
    const select = within(dialog).getByLabelText('Team access');
    expect(select).toHaveValue('none');
    await chooseOption(user, select, 'read');
    await waitFor(() => expect(patches(backend)[0]?.body).toEqual({ team_access: 'read' }));
    await waitFor(() => expect(within(dialog).getByLabelText('Team access')).toHaveValue('read'));
    await chooseOption(user, within(dialog).getByLabelText('Team access'), 'write');
    await waitFor(() => expect(patches(backend)[1]?.body).toEqual({ team_access: 'write' }));
  });

  it('adds a person with a level, changes it, and removes them', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    const dialog = await openDialog(user);
    expect(await within(dialog).findByText('No person has been added.')).toBeInTheDocument();

    // Search narrows the candidates.
    await user.type(within(dialog).getByLabelText('Search by name'), 'carla');
    await waitFor(() =>
      expect(within(dialog).queryByRole('button', { name: 'Add Bruno Verdi' })).toBeNull(),
    );
    await chooseOption(user, within(dialog).getByLabelText('Level to assign'), 'write');
    await user.click(await within(dialog).findByRole('button', { name: 'Add Carla Neri' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PUT')?.body).toEqual({ level: 'write' }),
    );
    const level = await within(dialog).findByLabelText('Level of Carla Neri');
    expect(level).toHaveValue('write');
    // She is no longer offered as a candidate.
    await waitFor(() =>
      expect(within(dialog).queryByRole('button', { name: 'Add Carla Neri' })).toBeNull(),
    );

    await chooseOption(user, level, 'read');
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.method === 'PUT')[1]?.body).toEqual({ level: 'read' }),
    );
    await waitFor(() =>
      expect(within(dialog).getByLabelText('Level of Carla Neri')).toHaveValue('read'),
    );

    await user.click(within(dialog).getByRole('button', { name: 'Remove Carla Neri' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
    expect(await within(dialog).findByText('No person has been added.')).toBeInTheDocument();
  });

  it('asks for acknowledgement when personal sources were used, explaining what readers see, then re-sends with the flag', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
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
    await chooseOption(user, within(dialog).getByLabelText('Team access'), 'read');
    const ack = await screen.findByRole('dialog', {
      name: 'Share personal sources too?',
    });
    expect(within(ack).getByText('Personal documents involved: 2.')).toBeInTheDocument();
    expect(
      within(ack).getByText(/will not be able to open your personal documents/),
    ).toBeInTheDocument();
    expect(within(ack).getByText(/may still quote parts/)).toBeInTheDocument();
    expect(attempts).toBe(1);

    await user.click(within(ack).getByRole('button', { name: 'Share anyway' }));
    await waitFor(() => expect(attempts).toBe(2));
    expect(bodies).toEqual([
      { team_access: 'read' },
      { team_access: 'read', acknowledge_personal_sources: true },
    ]);
    const back = await screen.findByRole('dialog', { name: 'Share session' });
    expect(within(back).getByLabelText('Team access')).toHaveValue('read');
    expect(
      screen.queryByRole('dialog', { name: 'Share personal sources too?' }),
    ).not.toBeInTheDocument();
  });

  it('acknowledgement also applies to the first person added, and cancelling changes nothing', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    server.use(
      http.put('/api/v1/sessions/s1/members/:user', () =>
        HttpResponse.json(errorBody('personal_sources_require_acknowledgement'), { status: 409 }),
      ),
    );
    const dialog = await openDialog(user);
    await user.click(await within(dialog).findByRole('button', { name: 'Add Bruno Verdi' }));
    const ack = await screen.findByRole('dialog', {
      name: 'Share personal sources too?',
    });
    await user.click(within(ack).getByRole('button', { name: 'Cancel' }));
    const back = await screen.findByRole('dialog', { name: 'Share session' });
    expect(within(back).getByText('No person has been added.')).toBeInTheDocument();
    expect(backend.members['s1'] ?? []).toHaveLength(0);
  });

  it('cancelling the acknowledgement leaves the session private', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('personal_sources_require_acknowledgement'), { status: 409 }),
      ),
    );
    const dialog = await openDialog(user);
    await chooseOption(user, within(dialog).getByLabelText('Team access'), 'write');
    const ack = await screen.findByRole('dialog', {
      name: 'Share personal sources too?',
    });
    await user.click(within(ack).getByRole('button', { name: 'Cancel' }));
    const back = await screen.findByRole('dialog', { name: 'Share session' });
    expect(within(back).getByLabelText('Team access')).toHaveValue('none');
  });

  it('shows the server refusal while an answer is streaming (409 stream_in_progress)', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('stream_in_progress'), { status: 409 }),
      ),
    );
    const dialog = await openDialog(user);
    await chooseOption(user, within(dialog).getByLabelText('Team access'), 'read');
    expect(await within(dialog).findByText(/answer is already arriving/)).toBeInTheDocument();
    expect(within(dialog).getByLabelText('Team access')).toHaveValue('none');
  });

  it('blocks the share button locally while an answer arrives, and says why', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: {
        messages: freshMessages(),
        stream: { frames: [frame('phase', { phase: 'balthasar' })], hang: true },
      },
    });
    await user.type(await screen.findByLabelText('Your question'), 'Domanda{Enter}');
    const button = screen.getByRole('button', { name: 'Share' });
    await waitFor(() => expect(button).toHaveAttribute('aria-disabled', 'true'));
    expect(
      screen.getByText(/You cannot change the sharing while an answer is arriving/),
    ).toBeInTheDocument();
  });

  it('is reachable by keyboard: focus enters the dialog and Escape returns it to the button', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), candidates },
    });
    const opener = await screen.findByRole('button', { name: 'Share' });
    await user.click(opener);
    const dialog = await screen.findByRole('dialog', { name: 'Share session' });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(opener).toHaveFocus();
  });

  it('is not offered to people who do not own the session', async () => {
    renderSessions('/sessions/s1', {
      backend: {
        sessions: [makeSession({ owned: false, owner_id: OTHER_USER, my_level: 'write' })],
      },
    });
    await screen.findByText('Your level: write');
    expect(screen.queryByRole('button', { name: 'Share' })).not.toBeInTheDocument();
  });
});

describe('files that become visible with the first share', () => {
  const withFiles = () => ({
    messages: freshMessages(),
    candidates,
    sessions: [makeSession({ attachment_count: 3, attachment_inactive_count: 1 })],
  });

  it('warns with the counts before the change, and cancelling sends nothing', async () => {
    const { user, backend } = renderSessions('/sessions/s1', { backend: withFiles() });
    const dialog = await openDialog(user);
    const team = () => screen.getByRole('combobox', { name: /Team access/ });
    await chooseOption(user, within(dialog).getByRole('combobox', { name: /Team access/ }), 'read');
    let warning = await screen.findByRole('dialog', { name: 'Share the attachments too?' });
    expect(within(warning).getByText(/^3 attachments/)).toBeInTheDocument();
    expect(within(warning).getByText(/inactive versions of questions: 1/)).toBeInTheDocument();
    await user.click(within(warning).getByRole('button', { name: 'Cancel' }));
    expect(patches(backend)).toHaveLength(0);
    await chooseOption(user, team(), 'read');
    warning = await screen.findByRole('dialog', { name: 'Share the attachments too?' });
    await user.click(within(warning).getByRole('button', { name: 'Share anyway' }));
    await waitFor(() => expect(patches(backend)).toHaveLength(1));
  });

  it('warns before the first person is added', async () => {
    const { user, backend } = renderSessions('/sessions/s1', { backend: withFiles() });
    const dialog = await openDialog(user);
    await user.click(await within(dialog).findByRole('button', { name: 'Add Bruno Verdi' }));
    await screen.findByRole('dialog', { name: 'Share the attachments too?' });
    expect(backend.calls.filter((c) => c.method === 'PUT')).toHaveLength(0);
  });
});
