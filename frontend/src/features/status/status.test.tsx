import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { queryKeys } from '../../api/keys';
import type { SystemStatusResponse } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeStatus } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { detailedStatus } from './testing';

const MEMBER = ['sessions.use'];

function serve(body: SystemStatusResponse, permissions: string[] = MEMBER) {
  mockAuthServer(makeMe({ permissions }));
  server.use(http.get('/api/v1/status', () => HttpResponse.json(body)));
}

const main = () => within(screen.getByRole('main'));
const cards = () => within(screen.getByRole('group', { name: 'Module details' }));
const board = () => document.querySelector('svg[aria-label]') as SVGSVGElement;
const alternative = () => within(screen.getByRole('list', { name: 'Module status' }));

describe('Stato page: all operational', () => {
  it('draws the verdict in words, three panels and a text alternative', async () => {
    serve(makeStatus());
    renderApp('/status');
    expect(
      await screen.findByRole('heading', { name: 'System operational', level: 2 }),
    ).toBeInTheDocument();
    expect(board()).toHaveAccessibleName(
      'System status board: system operational, 3 of 3 modules operational',
    );
    const drawing = within(board() as unknown as HTMLElement);
    expect(drawing.getByText('3 of 3 operational')).toBeInTheDocument();
    expect(drawing.getAllByText('Operational').length).toBeGreaterThanOrEqual(4); // 3 panels + stamp
    const items = alternative().getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent('Casper (Interface): Operational');
    expect(items[1]).toHaveTextContent('Melchior (Knowledge): Operational');
    expect(items[2]).toHaveTextContent('Balthasar (Models): Operational');
    expect(items[0]).toHaveTextContent('The API and the database are working.');
  });

  it('writes the time of the check under the tabs and has no stripe', async () => {
    serve(makeStatus());
    renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    expect(main().getByText(/checked \d{2}:\d{2}:\d{2} · every 30 s/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows one equal card per module with the status word, in canonical order', async () => {
    serve(makeStatus());
    renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    const headings = cards()
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent);
    expect(headings).toEqual(['Casper', 'Melchior', 'Balthasar']);
    expect(cards().getAllByText('Operational')).toHaveLength(3);
  });

  it('without detail rights shows only a note, no details', async () => {
    serve(makeStatus());
    renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    expect(main().queryByText('Database')).toBeNull();
    expect(main().getByText(/Details are reserved/)).toBeInTheDocument();
  });
});

describe('Stato page: with details', () => {
  it('fills the panels with real facts and the cards with the full details', async () => {
    const body = detailedStatus();
    body.balthasar.status = 'degraded';
    body.balthasar.label = 'Some model providers are not answering';
    body.verdict = 'degraded';
    serve(body, [...MEMBER, 'providers.manage']);
    renderApp('/status');
    await screen.findByRole('heading', { name: 'System degraded' });
    const drawing = within(board() as unknown as HTMLElement);
    expect(drawing.getByText('Database reachable')).toBeInTheDocument();
    expect(drawing.getByText('Providers 1/2 operational')).toBeInTheDocument();
    expect(drawing.getByText('Locale: Down')).toBeInTheDocument();
    expect(drawing.getByText('0.10.0', { exact: false })).toBeInTheDocument();
    // Full details below
    expect(cards().getByText('reachable')).toBeInTheDocument();
    expect(cards().getByText('multilingual-e5-base (768)')).toBeInTheDocument();
    expect(cards().getByText('running')).toBeInTheDocument();
    expect(cards().getByText('connection refused')).toBeInTheDocument();
    expect(cards().getAllByText(/Last check:/).length).toBe(2);
  });
});

describe('Stato page: degraded and down', () => {
  it('puts a degraded module first, with a stripe in its card only', async () => {
    serve(makeStatus({ melchior: { status: 'degraded', label: 'Indexing is falling behind' } }));
    renderApp('/status');
    await screen.findByRole('heading', { name: 'System degraded' });
    const headings = cards()
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent);
    expect(headings).toEqual(['Melchior', 'Casper', 'Balthasar']);
    const alerts = screen.getAllByRole('alert');
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent('Needs attention: Indexing is falling behind.');
    expect(document.getElementById('status-card-melchior')).toContainElement(alerts[0]!);
    expect(main().getByText('2 of 3 operational', { selector: 'p' })).toBeInTheDocument();
    expect(alternative().getAllByRole('listitem')[1]).toHaveTextContent(
      'Melchior (Knowledge): Degraded',
    );
  });

  it('puts a down module first and adds the critical band when the system is critical', async () => {
    serve(
      makeStatus({
        critical: true,
        balthasar: { status: 'down', label: 'No model provider is usable' },
      }),
    );
    renderApp('/status');
    expect(await screen.findByRole('heading', { name: 'System down' })).toBeInTheDocument();
    const headings = cards()
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent);
    expect(headings[0]).toBe('Balthasar');
    const alerts = screen.getAllByRole('alert');
    expect(alerts.some((a) => a.textContent?.includes('Critical alert'))).toBe(true);
    expect(alerts.some((a) => a.textContent?.includes('No model provider is usable.'))).toBe(true);
    expect(alternative().getAllByRole('listitem')[2]).toHaveTextContent('Balthasar (Models): Down');
  });
});

describe('Stato page: loading and error', () => {
  it('draws neutral panels with a written message when the call fails', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(errorBody('boom'), { status: 500 })),
    );
    renderApp('/status');
    expect(await screen.findByText('Could not read the system status.')).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Status not available', level: 2 }),
    ).toBeInTheDocument();
    expect(board()).toHaveAccessibleName('System status board: status not available');
    for (const item of alternative().getAllByRole('listitem')) {
      expect(item).toHaveTextContent('Unknown');
    }
    expect(
      within(board() as unknown as HTMLElement).getAllByText('Unknown').length,
    ).toBeGreaterThan(0);
  });

  it('draws neutral panels while the answer is on its way', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(http.get('/api/v1/status', () => new Promise(() => undefined)));
    renderApp('/status');
    await screen.findByRole('list', { name: 'Module status' });
    expect(board()).toHaveAccessibleName('System status board: status not available');
    expect(alternative().getAllByRole('listitem')[0]).toHaveTextContent(
      'Casper (Interface): Unknown',
    );
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('Stato page: refresh and shortcuts', () => {
  it('refreshes on demand and on `r`, on the one shared query', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    let calls = 0;
    server.use(
      http.get('/api/v1/status', () => {
        calls += 1;
        return HttpResponse.json(
          calls === 1
            ? makeStatus()
            : makeStatus({ casper: { status: 'down', label: 'The database is not reachable' } }),
        );
      }),
    );
    const { user, client } = renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    const region = screen.getByRole('region', { name: 'System status' });
    expect(within(region).getAllByRole('link')[0]).toHaveTextContent('Operational');

    await user.click(main().getByRole('button', { name: 'Refresh now' }));
    await screen.findByRole('heading', { name: 'System down' });
    await waitFor(() => expect(within(region).getAllByRole('link')[0]).toHaveTextContent('Down'));
    expect(calls).toBe(2);

    await user.keyboard('r');
    await waitFor(() => expect(calls).toBe(3));

    const query = client.getQueryCache().find({ queryKey: queryKeys.status });
    expect(query?.observers[0]?.options.refetchInterval).toBe(30_000);
  });

  it('opens the console view with `c`', async () => {
    serve(makeStatus());
    const { user, router } = renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    await user.keyboard('c');
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/console'));
  });
});

describe('Stato page: context menu', () => {
  it('opens on right-click on a module card and goes to its details', async () => {
    serve(makeStatus());
    const { user } = renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    const card = document.getElementById('status-card-melchior') as HTMLElement;
    fireEvent.contextMenu(card);
    const item = await screen.findByRole('menuitem', { name: 'Open details' });
    await user.click(item);
    expect(card).toHaveFocus();
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('opens with Shift+F10 on a focused card and offers Modelli for Balthasar', async () => {
    serve(makeStatus());
    const { user } = renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    const card = document.getElementById('status-card-balthasar') as HTMLElement;
    card.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Open Models' })).toBeInTheDocument();
  });

  it('reaches a panel of the drawing by keyboard', async () => {
    serve(makeStatus());
    const { user } = renderApp('/status');
    const panel = await screen.findByRole('group', { name: /^Casper: Operational/ });
    (panel as HTMLElement).focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
  });

  it('opens on right-click on a panel of the drawing', async () => {
    serve(makeStatus());
    renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    fireEvent.contextMenu(board().querySelector('[data-module="casper"]') as Element);
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
  });

  it('opens on a provider of the detail card and offers the test only with providers.manage', async () => {
    serve(detailedStatus(), [...MEMBER, 'providers.manage']);
    const { user } = renderApp('/status');
    await screen.findByRole('heading', { name: 'System degraded' }).catch(() => undefined);
    const item = (await screen.findByText('Locale', { selector: 'strong' })).closest(
      'li',
    ) as HTMLElement;
    item.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Test provider' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
  });
});
