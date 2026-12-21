import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { makeSession, OTHER_USER } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const sessions = () => [
  makeSession({ id: 's1', title: 'Analisi del phishing' }),
  makeSession({
    id: 's2',
    title: 'Incidente DNS',
    owned: false,
    owner_id: OTHER_USER,
    owner_display_name: 'Bruno Verdi',
    visibility: 'shared',
  }),
  makeSession({ id: 's3', title: 'Vecchia indagine', archived_at: '2026-12-01T00:00:00Z' }),
];

describe('session list', () => {
  it('shows own and shared sessions with owner and shared badge, archived hidden by default', async () => {
    renderSessions('/sessioni', { backend: { sessions: sessions() } });
    expect(await screen.findByRole('link', { name: 'Analisi del phishing' })).toBeInTheDocument();
    const shared = screen.getByRole('link', { name: 'Incidente DNS' }).closest('tr')!;
    expect(within(shared).getByText('Condivisa')).toBeInTheDocument();
    expect(within(shared).getByText('Bruno Verdi')).toBeInTheDocument();
    expect(screen.queryByText('Vecchia indagine')).not.toBeInTheDocument();
    // Only the owner has actions.
    expect(within(shared).queryByRole('button')).not.toBeInTheDocument();
  });

  it('shows my level on sessions of other people, under the scope «Condivise con me»', async () => {
    renderSessions('/sessioni', {
      backend: {
        sessions: [
          makeSession({ id: 's1', title: 'Mia' }),
          makeSession({
            id: 's2',
            title: 'Incidente DNS',
            owned: false,
            owner_id: OTHER_USER,
            owner_display_name: 'Bruno Verdi',
            visibility: 'shared',
            team_access: 'write',
            my_level: 'write',
          }),
        ],
      },
    });
    const shared = (await screen.findByRole('link', { name: 'Incidente DNS' })).closest('tr')!;
    expect(within(shared).getByText('Il tuo livello: scrittura')).toBeInTheDocument();
    const own = screen.getByRole('link', { name: 'Mia' }).closest('tr')!;
    expect(within(own).queryByText(/Il tuo livello/)).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Condivise con me' })).toBeInTheDocument();
  });

  it('filters by scope and by archived, sending the filters to the API', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await screen.findByRole('link', { name: 'Analisi del phishing' });

    await user.selectOptions(screen.getByLabelText('Mostra'), 'shared');
    await waitFor(() =>
      expect(screen.queryByRole('link', { name: 'Analisi del phishing' })).not.toBeInTheDocument(),
    );
    expect(screen.getByRole('link', { name: 'Incidente DNS' })).toBeInTheDocument();
    expect(backend.calls.some((c) => c.search.includes('scope=shared'))).toBe(true);

    await user.selectOptions(screen.getByLabelText('Mostra'), 'mine');
    await user.click(screen.getByRole('switch', { name: 'Mostra le archiviate' }));
    expect(await screen.findByRole('link', { name: 'Vecchia indagine' })).toBeInTheDocument();
    expect(backend.calls.some((c) => c.search.includes('include_archived=true'))).toBe(true);
    expect(screen.getByText('Archiviata')).toBeInTheDocument();
  });

  it('renames a session', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await screen.findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Azioni per la sessione «Analisi del phishing»' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Rinomina' }));
    const dialog = await screen.findByRole('dialog', { name: 'Rinomina la sessione' });
    const field = within(dialog).getByLabelText('Titolo');
    await user.clear(field);
    await user.type(field, 'Phishing HR');
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        title: 'Phishing HR',
      }),
    );
  });

  it('archives and restores a session', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await screen.findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Azioni per la sessione «Analisi del phishing»' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Archivia' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ archived: true }),
    );
    await waitFor(() =>
      expect(screen.queryByRole('link', { name: 'Analisi del phishing' })).not.toBeInTheDocument(),
    );
  });

  it('asks for confirmation before deleting', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await screen.findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Azioni per la sessione «Analisi del phishing»' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const dialog = await screen.findByRole('dialog', { name: 'Eliminare la sessione?' });
    expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(false);
    await user.click(within(dialog).getByRole('button', { name: 'Elimina la sessione' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
    await waitFor(() =>
      expect(screen.queryByRole('link', { name: 'Analisi del phishing' })).not.toBeInTheDocument(),
    );
  });

  it('shows the empty state with a call to action', async () => {
    renderSessions('/sessioni', { backend: { sessions: [] } });
    expect(
      await screen.findByRole('heading', { name: 'Nessuna sessione', level: 2 }),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Inizia una sessione' })).toHaveAttribute(
      'href',
      '/sessioni/nuova',
    );
  });

  it('shows an error with a retry when the list cannot be loaded', async () => {
    const { user } = renderSessions('/sessioni');
    server.use(
      http.get('/api/v1/sessions', () => HttpResponse.json({ detail: 'boom' }, { status: 500 })),
    );
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    server.use(
      http.get('/api/v1/sessions', () =>
        HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Riprova' }));
    expect(
      await screen.findByRole('heading', { name: 'Nessuna sessione', level: 2 }),
    ).toBeInTheDocument();
  });
});
