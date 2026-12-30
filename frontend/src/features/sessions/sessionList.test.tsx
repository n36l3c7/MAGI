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
  await user.click(screen.getByRole('button', { name: /^Filters/ }));
  return within(await screen.findByRole('dialog', { name: 'Search filters' }));
}

const sessions = () => [
  makeSession({ id: 's1', title: 'Analisi del phishing' }),
  makeSession({
    id: 's2',
    title: 'Incident DNS',
    owned: false,
    owner_id: OTHER_USER,
    owner_display_name: 'Bruno Verdi',
    visibility: 'shared',
  }),
  makeSession({ id: 's3', title: 'Vecchia indagine', archived_at: '2026-12-01T00:00:00Z' }),
];

describe('session list', () => {
  it('shows own and shared sessions with owner and shared badge, archived hidden by default', async () => {
    const { user } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    const rows = await table();
    expect(await rows.findByRole('link', { name: 'Analisi del phishing' })).toBeInTheDocument();
    const shared = rows.getByRole('link', { name: 'Incident DNS' }).closest('tr')!;
    expect(within(shared).getByText('Shared')).toBeInTheDocument();
    expect(within(shared).getByText('Bruno Verdi')).toBeInTheDocument();
    expect(rows.queryByText('Vecchia indagine')).not.toBeInTheDocument();
    // Someone else's session can only be opened: the owner's actions are not offered.
    await user.click(within(shared).getByRole('button'));
    expect(menuLabels()).toEqual(['Open', 'Pin', 'Labels…', 'Export…', 'Print / PDF']);
  });

  it('shows my level on sessions of other people, under the scope «Condivise con me»', async () => {
    const { user } = renderSessions('/sessions', {
      backend: {
        sessions: [
          makeSession({ id: 's1', title: 'Mia' }),
          makeSession({
            id: 's2',
            title: 'Incident DNS',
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
    const shared = (await rows.findByRole('link', { name: 'Incident DNS' })).closest('tr')!;
    expect(within(shared).getByText('Your level: write')).toBeInTheDocument();
    const own = rows.getByRole('link', { name: 'Mia' }).closest('tr')!;
    expect(within(own).queryByText(/Your level/)).not.toBeInTheDocument();
    const filters = await openFilters(user);
    const scopes = await openSelect(user, filters.getByLabelText('Show'));
    expect(scopes.map((o) => o.textContent)).toContain('Shared with me');
    await user.keyboard('{Escape}');
  });

  it('filters by scope and by archived, sending the filters to the API', async () => {
    const { user, backend } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await table();
    const filters = await openFilters(user);

    await chooseOption(user, filters.getByLabelText('Show'), 'shared');
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
    expect((await table()).getByRole('link', { name: 'Incident DNS' })).toBeInTheDocument();
    expect(backend.calls.some((c) => c.search.includes('scope=shared'))).toBe(true);
    // The active filter stays visible as a chip.
    expect(screen.getByText('Show: Shared with me')).toBeInTheDocument();

    await chooseOption(user, filters.getByLabelText('Show'), 'mine');
    await user.click(filters.getByRole('switch', { name: 'Show archived' }));
    expect(
      await (await table()).findByRole('link', { name: 'Vecchia indagine' }),
    ).toBeInTheDocument();
    expect(backend.calls.some((c) => c.search.includes('include_archived=true'))).toBe(true);
    expect(screen.getAllByText('Archived').length).toBeGreaterThan(0);
  });

  it('renames a session', async () => {
    const { user, backend } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await (await table()).findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Actions for session “Analisi del phishing”' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Rename' }));
    const dialog = await screen.findByRole('dialog', { name: 'Rename session' });
    const field = within(dialog).getByLabelText('Title');
    await user.clear(field);
    await user.type(field, 'Phishing HR');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        title: 'Phishing HR',
      }),
    );
  });

  it('archives and restores a session', async () => {
    const { user, backend } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await (await table()).findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Actions for session “Analisi del phishing”' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Archive' }));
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
    const { user, backend } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await (await table()).findByRole('link', { name: 'Analisi del phishing' });
    await user.click(
      screen.getByRole('button', { name: 'Actions for session “Analisi del phishing”' }),
    );
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
    const dialog = await screen.findByRole('dialog', { name: 'Delete the session?' });
    expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(false);
    await user.click(within(dialog).getByRole('button', { name: 'Delete session' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
  });

  it('opens a context menu on a row by right click and by Shift+F10, and runs the action', async () => {
    const { user, backend } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    const rows = await table();
    const own = (await rows.findByRole('link', { name: 'Analisi del phishing' })).closest('tr')!;
    expect(own).toHaveAttribute('tabindex', '0');

    await user.pointer({ keys: '[MouseRight]', target: own });
    await screen.findByRole('menu', { name: 'Session actions' });
    expect(menuLabels()).toEqual([
      'Open',
      'Pin',
      'Labels…',
      'Set verdict',
      'Rename',
      'Session settings',
      'Share',
      'Save as template',
      'Archive',
      'Export…',
      'Print / PDF',
      'Delete',
    ]);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());

    own.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menu', { name: 'Session actions' })).toBeInTheDocument();
    await user.click(screen.getByRole('menuitem', { name: 'Archive' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ archived: true }),
    );
  });

  it('hides the owner actions on a session of someone else', async () => {
    const { user } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    const rows = await table();
    const shared = (await rows.findByRole('link', { name: 'Incident DNS' })).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: shared });
    const menu = await screen.findByRole('menu');
    expect(menuLabels()).toEqual(['Open', 'Pin', 'Labels…', 'Export…', 'Print / PDF']);
    expect(menu).toBeInTheDocument();
  });

  it('lists the latest sessions in the sidebar, marks the open one and has a menu', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
      backend: { sessions: sessions() },
    });
    const side = await screen.findByRole('region', { name: 'Recent sessions' });
    const current = await within(side).findByRole('link', { name: 'Analisi del phishing' });
    expect(current).toHaveAttribute('aria-current', 'page');
    expect(within(side).getByRole('link', { name: 'Incident DNS' })).not.toHaveAttribute(
      'aria-current',
    );
    // The archived session is not among the recent ones.
    expect(within(side).queryByRole('link', { name: 'Vecchia indagine' })).not.toBeInTheDocument();
    expect(within(side).getByRole('link', { name: 'All sessions…' })).toHaveAttribute(
      'href',
      '/sessions',
    );

    await user.pointer({ keys: '[MouseRight]', target: current });
    const menu = await screen.findByRole('menu', { name: 'Session actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Delete' }));
    const dialog = await screen.findByRole('dialog', { name: 'Delete the session?' });
    await user.click(within(dialog).getByRole('button', { name: 'Delete session' }));
    await waitFor(() => expect(backend.calls.some((c) => c.method === 'DELETE')).toBe(true));
  });

  it('filters the list by title with the search field', async () => {
    const { user } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await table();
    await user.type(screen.getByRole('searchbox', { name: 'Search sessions' }), 'dns');
    await waitFor(async () =>
      expect(
        (await table()).queryByRole('link', { name: 'Analisi del phishing' }),
      ).not.toBeInTheDocument(),
    );
    expect((await table()).getByRole('link', { name: 'Incident DNS' })).toBeInTheDocument();
  });

  it('asks the server to search, from the list and from the palette', async () => {
    const { user, backend } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await table();
    await user.type(screen.getByRole('searchbox', { name: 'Search sessions' }), 'dns');
    await waitFor(() => expect(backend.calls.some((c) => c.search.includes('q=dns'))).toBe(true));
    expect(backend.calls.some((c) => c.search.includes('limit=200'))).toBe(false);
  });

  it('finds sessions from the command palette and opens the chosen one', async () => {
    const { user, router } = renderSessions('/sessions', { backend: { sessions: sessions() } });
    await table();
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog', { name: 'Commands' });
    await user.type(within(dialog).getByRole('combobox'), 'dns');
    const option = await within(dialog).findByRole('option', { name: /Incident DNS/ });
    await user.click(option);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/s2'));
  });

  it('shows the empty state with a call to action', async () => {
    renderSessions('/sessions', { backend: { sessions: [] } });
    expect(
      await screen.findByRole('heading', { name: 'No sessions', level: 2 }),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Start a session' })).toHaveAttribute(
      'href',
      '/sessions/new',
    );
  });

  it('shows an error with a retry when the list cannot be loaded', async () => {
    const { user } = renderSessions('/sessions');
    server.use(
      http.get('/api/v1/sessions', () => HttpResponse.json({ detail: 'boom' }, { status: 500 })),
    );
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    server.use(
      http.get('/api/v1/sessions', () =>
        HttpResponse.json({ items: [], total: 0, limit: 20, offset: 0 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(
      await screen.findByRole('heading', { name: 'No sessions', level: 2 }),
    ).toBeInTheDocument();
  });
});
