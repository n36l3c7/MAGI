import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { makeSession, OTHER_USER } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { chooseOption, openSelect } from '../../test/select';

/** The table of the list page: the sidebar repeats the titles as links. */
/** Labels of the open menu's rows (without the key hints). */
const menuLabels = () =>
  screen.getAllByRole('menuitem').map((i) => i.firstElementChild?.textContent);

const table = async () => within(await screen.findByRole('table'));

/** Opens the "Filtri" popover and returns it. */
async function openFilters(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(screen.getByRole('button', { name: /^Filtri/ }));
  return within(await screen.findByRole('dialog', { name: 'Filtri di ricerca' }));
}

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
    const { user } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    const rows = await table();
    expect(await rows.findByRole('link', { name: 'Analisi del phishing' })).toBeInTheDocument();
    const shared = rows.getByRole('link', { name: 'Incidente DNS' }).closest('tr')!;
    expect(within(shared).getByText('Condivisa')).toBeInTheDocument();
    expect(within(shared).getByText('Bruno Verdi')).toBeInTheDocument();
    expect(rows.queryByText('Vecchia indagine')).not.toBeInTheDocument();
    // Someone else's session can only be opened: the owner's actions are not offered.
    await user.click(within(shared).getByRole('button'));
    expect(menuLabels()).toEqual(['Apri', 'Fissa', 'Etichette…', 'Esporta…', 'Stampa / PDF']);
  });

  it('shows my level on sessions of other people, under the scope «Condivise con me»', async () => {
    const { user } = renderSessions('/sessioni', {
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
    const rows = await table();
    const shared = (await rows.findByRole('link', { name: 'Incidente DNS' })).closest('tr')!;
    expect(within(shared).getByText('Il tuo livello: scrittura')).toBeInTheDocument();
    const own = rows.getByRole('link', { name: 'Mia' }).closest('tr')!;
    expect(within(own).queryByText(/Il tuo livello/)).not.toBeInTheDocument();
    const filters = await openFilters(user);
    const scopes = await openSelect(user, filters.getByLabelText('Mostra'));
    expect(scopes.map((o) => o.textContent)).toContain('Condivise con me');
    await user.keyboard('{Escape}');
  });

  it('filters by scope and by archived, sending the filters to the API', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await table();
    const filters = await openFilters(user);

    await chooseOption(user, filters.getByLabelText('Mostra'), 'shared');
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
    expect((await table()).getByRole('link', { name: 'Incidente DNS' })).toBeInTheDocument();
    expect(backend.calls.some((c) => c.search.includes('scope=shared'))).toBe(true);
    // The active filter stays visible as a chip.
    expect(screen.getByText('Mostra: Condivise con me')).toBeInTheDocument();

    await chooseOption(user, filters.getByLabelText('Mostra'), 'mine');
    await user.click(filters.getByRole('switch', { name: 'Mostra le archiviate' }));
    expect(
      await (await table()).findByRole('link', { name: 'Vecchia indagine' }),
    ).toBeInTheDocument();
    expect(backend.calls.some((c) => c.search.includes('include_archived=true'))).toBe(true);
    expect(screen.getAllByText('Archiviata').length).toBeGreaterThan(0);
  });

  it('renames a session', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await (await table()).findByRole('link', { name: 'Analisi del phishing' });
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
    await (await table()).findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Azioni per la sessione «Analisi del phishing»' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Archivia' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ archived: true }),
    );
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
  });

  it('asks for confirmation before deleting', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await (await table()).findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Azioni per la sessione «Analisi del phishing»' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const dialog = await screen.findByRole('dialog', { name: 'Eliminare la sessione?' });
    expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(false);
    await user.click(within(dialog).getByRole('button', { name: 'Elimina la sessione' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
  });

  it('opens a context menu on a row by right click and by Shift+F10, and runs the action', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    const rows = await table();
    const own = (await rows.findByRole('link', { name: 'Analisi del phishing' })).closest('tr')!;
    expect(own).toHaveAttribute('tabindex', '0');

    await user.pointer({ keys: '[MouseRight]', target: own });
    await screen.findByRole('menu', { name: 'Azioni sulla sessione' });
    expect(menuLabels()).toEqual([
      'Apri',
      'Fissa',
      'Etichette…',
      'Imposta verdetto',
      'Rinomina',
      'Impostazioni sessione',
      'Condividi',
      'Salva come modello',
      'Archivia',
      'Esporta…',
      'Stampa / PDF',
      'Elimina',
    ]);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());

    own.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menu', { name: 'Azioni sulla sessione' })).toBeInTheDocument();
    await user.click(screen.getByRole('menuitem', { name: 'Archivia' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ archived: true }),
    );
  });

  it('hides the owner actions on a session of someone else', async () => {
    const { user } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    const rows = await table();
    const shared = (await rows.findByRole('link', { name: 'Incidente DNS' })).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: shared });
    const menu = await screen.findByRole('menu');
    expect(menuLabels()).toEqual(['Apri', 'Fissa', 'Etichette…', 'Esporta…', 'Stampa / PDF']);
    expect(menu).toBeInTheDocument();
  });

  it('lists the latest sessions in the sidebar, marks the open one and has a menu', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { sessions: sessions() },
    });
    const side = await screen.findByRole('region', { name: 'Sessioni recenti' });
    const current = await within(side).findByRole('link', { name: 'Analisi del phishing' });
    expect(current).toHaveAttribute('aria-current', 'page');
    expect(within(side).getByRole('link', { name: 'Incidente DNS' })).not.toHaveAttribute(
      'aria-current',
    );
    // The archived session is not among the recent ones.
    expect(within(side).queryByRole('link', { name: 'Vecchia indagine' })).not.toBeInTheDocument();
    expect(within(side).getByRole('link', { name: 'Tutte le sessioni…' })).toHaveAttribute(
      'href',
      '/sessioni',
    );

    await user.pointer({ keys: '[MouseRight]', target: current });
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla sessione' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Elimina' }));
    const dialog = await screen.findByRole('dialog', { name: 'Eliminare la sessione?' });
    await user.click(within(dialog).getByRole('button', { name: 'Elimina la sessione' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
  });

  it('filters the list by title with the search field', async () => {
    const { user } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await table();
    await user.type(screen.getByRole('searchbox', { name: 'Cerca nelle sessioni' }), 'dns');
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
    expect((await table()).getByRole('link', { name: 'Incidente DNS' })).toBeInTheDocument();
  });

  it('asks the server to search, from the list and from the palette', async () => {
    const { user, backend } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await table();
    await user.type(screen.getByRole('searchbox', { name: 'Cerca nelle sessioni' }), 'dns');
    await waitFor(() => expect(backend.calls.some((c) => c.search.includes('q=dns'))).toBe(true));
    expect(backend.calls.some((c) => c.search.includes('limit=200'))).toBe(false);
  });

  it('finds sessions from the command palette and opens the chosen one', async () => {
    const { user, router } = renderSessions('/sessioni', { backend: { sessions: sessions() } });
    await table();
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog', { name: 'Comandi' });
    await user.type(within(dialog).getByRole('combobox'), 'dns');
    const option = await within(dialog).findByRole('option', { name: /Incidente DNS/ });
    await user.click(option);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni/s2'));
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
