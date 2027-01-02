import { listing } from '../../test/listing';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';
import { errorBody } from '../../test/fixtures';
import { D_RUNBOOK, READER_ONLY } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { server } from '../../test/server';

const IP = '10.0.0.5';
const URL_VALUE = 'http://evil.example.com/a/b?x=1';

const detail = (type: string, value: string) => ({
  type,
  value,
  documents: 2,
  first_seen: '2026-03-01T10:00:00Z',
  last_seen: '2026-06-01T10:00:00Z',
  items: [
    {
      document_id: D_RUNBOOK,
      title: 'Runbook ransomware',
      doc_type: 'runbook',
      collection_id: 'c1',
      collection_name: 'Incident response',
      tlp: 'amber',
      visibility: 'shared',
      updated_at: '2026-06-01T10:00:00Z',
      occurrences: 3,
      source: 'regex',
    },
  ],
  total: 2,
  cooccurring: [{ type: 'domain', value: 'evil.example.com', documents: 2 }],
  sessions: [{ session_id: 's1', title: 'Triage beacon', last_cited_at: '2026-06-02T09:00:00Z' }],
});

const searchItems = [
  { type: 'ip', value: IP, documents: 3 },
  { type: 'domain', value: 'evil.example.com', documents: 2 },
  { type: 'url', value: URL_VALUE, documents: 1 },
];

function mockEntities(calls: string[] = []) {
  server.use(
    http.get('/api/v1/entities/types', () =>
      HttpResponse.json(
        listing([
          { type: 'ip', count: 1 },
          { type: 'domain', count: 1 },
          { type: 'url', count: 1 },
        ]),
      ),
    ),
    http.get('/api/v1/entities/search', ({ request }) => {
      calls.push(new URL(request.url).search);
      const params = new URL(request.url).searchParams;
      const q = params.get('q') ?? '';
      const type = params.get('type') ?? '';
      const items = searchItems.filter(
        (e) => (!q || e.value.includes(q)) && (!type || e.type === type),
      );
      return HttpResponse.json({ items, total: items.length });
    }),
    http.get('/api/v1/entities/:type/detail', ({ params, request }) => {
      const value = new URL(request.url).searchParams.get('value') ?? '';
      if (value === 'missing') {
        return HttpResponse.json(errorBody('entity_not_found', 'nope'), { status: 404 });
      }
      return HttpResponse.json(detail(String(params.type), value));
    }),
  );
}

describe('entity search page', () => {
  it('lists entities with type tabs and counts, and filters by type and by text', async () => {
    const calls: string[] = [];
    const { user } = renderResources('/entities', undefined, () => mockEntities(calls));
    expect(await screen.findByRole('heading', { name: 'Entities', level: 1 })).toBeInTheDocument();
    const table = await screen.findByRole('table', { name: 'Entities found' });
    expect(within(table).getByRole('link', { name: IP })).toHaveAttribute(
      'href',
      `/entities/ip?v=${encodeURIComponent(IP)}`,
    );
    expect(within(table).getAllByRole('row')).toHaveLength(4);
    // The URL has slashes: it travels encoded, in the query string.
    expect(within(table).getByRole('link', { name: URL_VALUE })).toHaveAttribute(
      'href',
      `/entities/url?v=${encodeURIComponent(URL_VALUE)}`,
    );

    const tabs = screen.getByRole('tablist', { name: 'Entity types' });
    expect(within(tabs).getByRole('tab', { name: /All/ })).toHaveTextContent('3');
    await user.click(within(tabs).getByRole('tab', { name: /Domains/ }));
    await waitFor(() => expect(calls.at(-1)).toContain('type=domain'));
    await waitFor(() =>
      expect(within(screen.getByRole('table')).getAllByRole('row')).toHaveLength(2),
    );

    await user.click(within(tabs).getByRole('tab', { name: /All/ }));
    await user.type(screen.getByRole('searchbox', { name: 'Search for a value' }), 'nomatch');
    await waitFor(() => expect(calls.at(-1)).toContain('q=nomatch'));
    expect(await screen.findByText('No entity matches the search.')).toBeInTheDocument();
  });

  it('shows an error with a retry', async () => {
    renderResources('/entities', undefined, () => {
      mockEntities();
      server.use(
        http.get('/api/v1/entities/search', () =>
          HttpResponse.json(errorBody('internal_error', 'boom'), { status: 500 }),
        ),
      );
    });
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });

  it('opens a row menu with the entity actions', async () => {
    const { user, router } = renderResources('/entities', undefined, () => mockEntities());
    const row = (await screen.findByRole('link', { name: 'evil.example.com' })).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Entity actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Search in documents' }));
    await waitFor(() =>
      expect(router.state.location.pathname + router.state.location.search).toBe(
        '/resources?s=evil.example.com',
      ),
    );
  });
});

describe('entity page', () => {
  it('shows the summary, the documents, the co-occurring entities and the sessions', async () => {
    renderResources(`/entities/ip?v=${encodeURIComponent(IP)}`, undefined, () => mockEntities());
    expect(await screen.findByRole('heading', { name: IP, level: 1 })).toBeInTheDocument();
    const summary = screen.getByRole('region', { name: 'Summary' });
    expect(within(summary).getByText('First seen')).toBeInTheDocument();

    const docs = screen.getByRole('region', { name: 'Documents' });
    const row = within(docs).getByRole('link', { name: 'Runbook ransomware' }).closest('tr')!;
    expect(within(row).getByText('Incident response')).toBeInTheDocument();
    expect(within(row).getByText('TLP:AMBER')).toBeInTheDocument();
    expect(within(row).getByText('detected')).toBeInTheDocument();
    expect(within(docs).getByText('Showing 1 of 2 documents.')).toBeInTheDocument();

    const together = screen.getByRole('region', { name: 'Appears together with' });
    expect(within(together).getByRole('link', { name: 'evil.example.com' })).toHaveAttribute(
      'href',
      '/entities/domain?v=evil.example.com',
    );
    const sessions = screen.getByRole('region', { name: 'Sessions' });
    expect(within(sessions).getByRole('link', { name: 'Triage beacon' })).toHaveAttribute(
      'href',
      '/sessions/s1',
    );
  });

  it('answers 404 with a plain not-found page', async () => {
    renderResources('/entities/ip?v=missing', undefined, () => mockEntities());
    expect(await screen.findByText('Entity not found')).toBeInTheDocument();
    expect(screen.getByText('No entity matches this value.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'All entities' })).toBeInTheDocument();
  });

  it('carries a value with slashes in the query string', async () => {
    let seen = '';
    renderResources(`/entities/url?v=${encodeURIComponent(URL_VALUE)}`, undefined, () => {
      mockEntities();
      server.use(
        http.get('/api/v1/entities/url/detail', ({ request }) => {
          seen = new URL(request.url).searchParams.get('value') ?? '';
          return HttpResponse.json(detail('url', seen));
        }),
      );
    });
    expect(await screen.findByRole('heading', { name: URL_VALUE, level: 1 })).toBeInTheDocument();
    expect(seen).toBe(URL_VALUE);
  });
});

describe('entity chip menu', () => {
  async function chipOnPage() {
    const app = renderResources(`/entities/ip?v=${encodeURIComponent(IP)}`, undefined, () =>
      mockEntities(),
    );
    const together = await screen.findByRole('region', { name: 'Appears together with' });
    const chip = within(together).getByRole('link', { name: 'evil.example.com' });
    return { ...app, chip };
  }

  it('opens with right click and with Shift+F10, with the five actions', async () => {
    const { user, chip } = await chipOnPage();
    await user.pointer({ keys: '[MouseRight]', target: chip });
    let menu = await screen.findByRole('menu', { name: 'Entity actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual([
      'Open entity page',
      'Copy value',
      'Copy defanged',
      'Search in documents',
      'New session on this entity',
    ]);
    await user.keyboard('{Escape}');
    chip.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    menu = await screen.findByRole('menu', { name: 'Entity actions' });
    expect(menu).toBeInTheDocument();
  });

  it('copies the value in neutralised form', async () => {
    const { user, chip } = await chipOnPage();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    await user.pointer({ keys: '[MouseRight]', target: chip });
    await user.click(await screen.findByRole('menuitem', { name: 'Copy defanged' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('evil[.]example[.]com'));
  });

  it('starts a new session with the composer pre-filled', async () => {
    const { user, chip, router } = await chipOnPage();
    await user.pointer({ keys: '[MouseRight]', target: chip });
    await user.click(await screen.findByRole('menuitem', { name: 'New session on this entity' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/new'));
    expect(router.state.location.search).toBe('?q=evil.example.com');
  });
});

describe('session rows on the entity page', () => {
  it('open a menu with Apri, a new tab and the link, by right click and Shift+F10', async () => {
    const app = renderResources(`/entities/ip?v=${encodeURIComponent(IP)}`, undefined, () =>
      mockEntities(),
    );
    const list = await screen.findByRole('list', {
      name: 'Sessions that cited these documents',
    });
    const row = within(list).getByText('Triage beacon').closest('li')!;
    await app.user.pointer({ keys: '[MouseRight]', target: row });
    let menu = await screen.findByRole('menu', { name: 'Session actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Open', 'Open in a new tab', 'Copy link']);

    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    await app.user.click(within(menu).getByRole('menuitem', { name: 'Open in a new tab' }));
    expect(open).toHaveBeenCalledWith('/sessions/s1', '_blank', 'noopener');
    open.mockRestore();

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    row.focus();
    await app.user.keyboard('{Shift>}{F10}{/Shift}');
    menu = await screen.findByRole('menu', { name: 'Session actions' });
    await app.user.click(within(menu).getByRole('menuitem', { name: 'Copy link' }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/sessions/s1`),
    );

    row.focus();
    await app.user.keyboard('{Shift>}{F10}{/Shift}');
    await app.user.click(await screen.findByRole('menuitem', { name: 'Open' }));
    await waitFor(() => expect(app.router.state.location.pathname).toBe('/sessions/s1'));
  });
});

describe('navigation and palette', () => {
  it('has the sidebar entry and opens with g e', async () => {
    const { user, router } = renderResources('/resources', undefined, () => mockEntities());
    expect(await screen.findByRole('link', { name: 'Entities' })).toHaveAttribute(
      'href',
      '/entities',
    );
    await user.keyboard('ge');
    await waitFor(() => expect(router.state.location.pathname).toBe('/entities'));
  });

  it('hides the entry and the route without document permissions', async () => {
    renderResources('/entities', ['sessions.use'], () => mockEntities());
    await screen.findByRole('navigation', { name: 'Main navigation' });
    expect(screen.queryByRole('link', { name: 'Entities' })).not.toBeInTheDocument();
    expect(screen.queryByRole('table', { name: 'Entities found' })).not.toBeInTheDocument();
  });

  it('searches entities from the palette', async () => {
    const { user, router } = renderResources('/resources', READER_ONLY, () => mockEntities());
    await screen.findByRole('navigation', { name: 'Main navigation' });
    await user.keyboard('{Control>}k{/Control}');
    await user.type(screen.getByRole('combobox', { name: /Search for a command/ }), 'evil');
    const option = await screen.findByRole('option', { name: /^evil\.example\.com/ });
    await user.click(option);
    await waitFor(() => expect(router.state.location.pathname).toBe('/entities/domain'));
    expect(router.state.location.search).toBe('?v=evil.example.com');
  });
});

describe('entity page session rows', () => {
  it('offers the actions of the row from its context menu, by keyboard too', async () => {
    const { user, router } = renderResources(
      `/entities/ip?v=${encodeURIComponent(IP)}`,
      undefined,
      () => mockEntities(),
    );
    const list = await screen.findByRole('list', { name: /Sessions/ });
    const row = within(list).getByRole('listitem');
    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    const menu = await screen.findByRole('menu');
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(3);
    await user.click(within(menu).getAllByRole('menuitem')[0]!);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/s1'));
  });
});

describe('entity title menu', () => {
  it('offers copy, search and new session on right click', async () => {
    renderResources(`/entities/ip?v=${encodeURIComponent(IP)}`, undefined, () => mockEntities());
    fireEvent.contextMenu(await screen.findByRole('heading', { name: IP, level: 1 }));
    await screen.findByRole('menu', { name: 'Entity actions' });
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Copy value',
      'Copy defanged',
      'Search in documents',
      'New session on this entity',
    ]);
  });
});
