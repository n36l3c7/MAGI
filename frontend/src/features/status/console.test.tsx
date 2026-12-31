import { listing } from '../../test/listing';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { SystemStatusResponse } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { makeMe, makeProvider, makeStatus } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { detailedStatus } from './testing';

const MEMBER = ['sessions.use'];

function serve(body: SystemStatusResponse, permissions: string[] = MEMBER) {
  mockAuthServer(makeMe({ permissions }));
  server.use(http.get('/api/v1/status', () => HttpResponse.json(body)));
}

const board = () => document.querySelector('svg[aria-label]') as SVGSVGElement;
const inBoard = () => within(board() as unknown as HTMLElement);

const indicators = () => document.querySelectorAll('[data-indicator]');

function viewport(width: number, height: number) {
  Object.defineProperty(window, 'innerWidth', { value: width, configurable: true });
  Object.defineProperty(window, 'innerHeight', { value: height, configurable: true });
}
const providerCells = () => document.querySelectorAll('[data-provider]');
const provider = (id: string) => document.querySelector(`[data-provider="${id}"]`) as Element;

const TLP = { clear: 'any', green: 'any', amber: 'trusted', amber_strict: 'local', red: 'local' };

beforeEach(() => {
  viewport(1920, 1000);
  server.use(
    http.get('/api/v1/collections', () => HttpResponse.json(listing([]))),
    http.get('/api/v1/tlp-policy', () => HttpResponse.json(TLP)),
  );
});

afterEach(() => {
  viewport(1024, 768);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Console view: navigation', () => {
  it('opens from Stato, outside the sidebar shell, and goes back with the button', async () => {
    serve(makeStatus());
    const { user, router } = renderApp('/status');
    await screen.findByRole('heading', { name: 'System operational' });
    expect(screen.getByRole('region', { name: 'System status' })).toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: 'Console view' }));
    expect(
      await screen.findByRole('heading', { name: 'Console view', level: 1 }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/status/console');
    expect(screen.queryByRole('region', { name: 'System status' })).toBeNull();

    await user.click(screen.getByRole('link', { name: 'Back to Status' }));
    expect(await screen.findByRole('heading', { name: 'Status', level: 1 })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/status');
  });

  it('goes back with Esc', async () => {
    serve(makeStatus());
    const { user, router } = renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    await user.keyboard('{Escape}');
    await waitFor(() => expect(router.state.location.pathname).toBe('/status'));
  });

  it('stays behind the auth guard', async () => {
    mockAuthServer();
    const { router } = renderApp('/status/console');
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
  });

  it('refreshes with `r`', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    let calls = 0;
    server.use(
      http.get('/api/v1/status', () => {
        calls += 1;
        return HttpResponse.json(makeStatus());
      }),
    );
    const { user } = renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    await waitFor(() => expect(calls).toBe(1));
    await user.keyboard('r');
    await waitFor(() => expect(calls).toBe(2));
  });

  it('offers full screen only where the browser supports it', async () => {
    serve(makeStatus());
    const { unmount } = renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    expect(screen.queryByRole('button', { name: 'Full screen' })).toBeNull();
    unmount();

    Object.defineProperty(document, 'fullscreenEnabled', { value: true, configurable: true });
    const request = vi.fn(() => Promise.resolve());
    Element.prototype.requestFullscreen = request;
    try {
      const { user } = renderApp('/status/console');
      await user.click(await screen.findByRole('button', { name: 'Full screen' }));
      expect(request).toHaveBeenCalled();
    } finally {
      Reflect.deleteProperty(document, 'fullscreenEnabled');
      Reflect.deleteProperty(Element.prototype, 'requestFullscreen');
    }
  });
});

describe('Console view: layout and data', () => {
  it('lists one numbered check per real check, the triad and the provider cells', async () => {
    serve(detailedStatus({ critical: false }), [...MEMBER, 'providers.manage']);
    renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    await waitFor(() => expect(indicators()).toHaveLength(8));
    expect(inBoard().getByText('01')).toBeInTheDocument();
    expect(inBoard().getAllByText('Database').length).toBeGreaterThan(0);
    expect(inBoard().getAllByText('Down').length).toBeGreaterThan(0);
    for (const title of ['STATUS', 'VERDICT']) {
      expect(inBoard().getByText(new RegExp(`^${title}$`, 'i'))).toBeInTheDocument();
    }
    // The text alternative lists the same checks.
    expect(screen.getByRole('list', { name: 'Checks' })).toBeInTheDocument();
    expect(board().querySelectorAll('[data-module]')).toHaveLength(3);
    expect(providerCells()).toHaveLength(2);
    expect(inBoard().getByText('version 0.10.0')).toBeInTheDocument();
    // On one line, in its compact form where the full one does not fit.
    expect(screen.getByText(/^118( su |\/)120$/)).toBeInTheDocument();
    expect(await screen.findByText('TLP policy')).toBeInTheDocument();
    // Neither permission: no usage block and no events block.
    expect(screen.queryByText('Usage this month')).toBeNull();
    expect(screen.queryByText('Latest events')).toBeNull();
  });

  it('shows collections, month usage and the last events to whoever may read them', async () => {
    serve(makeStatus(), [...MEMBER, 'usage.read', 'audit.read']);
    server.use(
      http.get('/api/v1/collections', () =>
        HttpResponse.json(
          listing([
            {
              id: 'c1',
              name: 'Runbook',
              allowed_providers: [],
              document_count: 7,
              archived_at: null,
            },
          ]),
        ),
      ),
      http.get('/api/v1/usage', () =>
        HttpResponse.json({
          items: [],
          totals: { answers: 42, input_tokens: 10, output_tokens: 20, cost: null },
          currency: 'EUR',
        }),
      ),
      http.get('/api/v1/audit', () =>
        HttpResponse.json({
          items: [
            {
              id: 'a1',
              at: '2026-12-22T09:00:00Z',
              actor_id: 'u1',
              actor_username: 'mrossi',
              action: 'document.update',
              target_type: 'document',
              target_id: 'd1',
              details: {},
            },
          ],
          total: 1,
        }),
      ),
    );
    renderApp('/status/console');
    expect(await screen.findByText('Runbook')).toBeInTheDocument();
    expect(screen.getByText('7 docs')).toBeInTheDocument();
    expect(await screen.findByText('42')).toBeInTheDocument();
    expect(await screen.findByText('document.update')).toBeInTheDocument();
  });

  it('draws the board in the pixels of its container, and follows a resize', async () => {
    serve(makeStatus());
    renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    expect(board()).toHaveAttribute('viewBox', '0 0 1920 952');
    viewport(3440, 1440);
    act(() => {
      window.dispatchEvent(new Event('resize'));
    });
    expect(board()).toHaveAttribute('viewBox', '0 0 3440 1392');
  });

  it('turns into a plain list on a narrow screen, with the same menus', async () => {
    viewport(800, 900);
    serve(makeStatus());
    renderApp('/status/console');
    expect(await screen.findByText('No active alert')).toBeInTheDocument();
    expect(board()).toBeNull();
    fireEvent.contextMenu(document.querySelector('[data-module="melchior"] button') as Element);
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
  });

  it('shows the real failure reason, with the hazard stripes only when critical', async () => {
    const down = { status: 'down' as const, label: 'No model provider is usable' };
    serve(makeStatus({ balthasar: down }));
    const first = renderApp('/status/console');
    await waitFor(() => expect(document.querySelector('[data-alert]')).not.toBeNull());
    expect(document.querySelector('[data-alert]')).toHaveTextContent(/No model provider/);
    expect(board().querySelectorAll('rect[fill="url(#console-hazard)"]')).toHaveLength(0);
    expect(screen.queryByRole('alert')).toBeNull();
    first.unmount();

    serve(makeStatus({ critical: true, balthasar: down }));
    renderApp('/status/console');
    expect(await screen.findByRole('alert')).toHaveTextContent('Balthasar');
    expect(board().querySelectorAll('rect[fill="url(#console-hazard)"]')).toHaveLength(2);
  });

  it('says there is no alert when everything works', async () => {
    serve(makeStatus());
    renderApp('/status/console');
    expect(await screen.findByText('No active alert')).toBeInTheDocument();
    expect(document.querySelector('[data-alert]')).toBeNull();
  });

  it('draws neutral shapes with a written message when the call fails', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(http.get('/api/v1/status', () => HttpResponse.json({}, { status: 500 })));
    renderApp('/status/console');
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not read the system status.');
    expect(board()).toHaveAccessibleName('System status board: status not available');
    expect(inBoard().getAllByText('Unknown').length).toBeGreaterThan(0);
  });

  it('lists providers from GET /providers for members without details', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(makeStatus())),
      http.get('/api/v1/providers', () =>
        HttpResponse.json(
          listing([
            makeProvider({ id: 'claude', display_name: 'Claude' }),
            makeProvider({
              id: 'local',
              display_name: 'Locale',
              health: { status: 'down', detail: 'timeout' },
            }),
          ]),
        ),
      ),
    );
    renderApp('/status/console');
    await waitFor(() => expect(providerCells()).toHaveLength(2));
    expect(provider('local')).toHaveTextContent('Locale');
  });
});

describe('Console view: auto-refresh', () => {
  let calls = 0;
  const countdown = () => screen.getByTestId('countdown');
  const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

  async function open() {
    calls = 0;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(
      http.get('/api/v1/status', () => {
        calls += 1;
        return HttpResponse.json(makeStatus());
      }),
    );
    renderApp('/status/console');
    await screen.findByText('No active alert');
  }

  it('counts down and refetches every 30 seconds, showing the last update', async () => {
    await open();
    expect(calls).toBe(1);
    expect(screen.getByText(/last update \d\d:\d\d:\d\d/)).toBeInTheDocument();
    await advance(10_000);
    expect(countdown()).toHaveTextContent(/in (19|20) s/);
    await advance(21_000);
    await waitFor(() => expect(calls).toBe(2));
  });

  it('stops while paused, by button or `p`, and starts again', async () => {
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    expect(countdown()).toHaveTextContent('paused');
    await advance(90_000);
    expect(calls).toBe(1);
    fireEvent.keyDown(document.body, { key: 'p' });
    expect(screen.getByRole('button', { name: 'Pause' })).toBeInTheDocument();
    await advance(31_000);
    await waitFor(() => expect(calls).toBe(2));
  });

  it('does not refresh while the tab is hidden', async () => {
    await open();
    const state = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await advance(90_000);
    expect(calls).toBe(1);
    state.mockReturnValue('visible');
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await advance(31_000);
    await waitFor(() => expect(calls).toBe(2));
  });

  it('refreshes at once from the button and starts the count again', async () => {
    await open();
    await advance(10_000);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh now' }));
    await waitFor(() => expect(calls).toBe(2));
    expect(countdown()).toHaveTextContent('in 30 s');
  });
});

describe('Console view: context menu', () => {
  it('reaches the hexagons of the drawing by keyboard', async () => {
    serve(makeStatus());
    const { user } = renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    const hexagon = await screen.findByRole('group', { name: /^Melchior: Operational/ });
    expect(hexagon).toHaveAttribute('tabindex', '0');
    (hexagon as HTMLElement).focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(hexagon).toHaveFocus();
    fireEvent.keyDown(hexagon, { key: 'ContextMenu' });
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
  });

  it('opens on a module hexagon', async () => {
    serve(makeStatus());
    renderApp('/status/console');
    await screen.findByRole('heading', { name: 'Console view' });
    fireEvent.contextMenu(board().querySelector('[data-module="melchior"]') as Element);
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
  });

  it('offers the provider test only with providers.manage, and runs it', async () => {
    mockAuthServer(makeMe({ permissions: [...MEMBER, 'providers.manage'] }));
    let tested = '';
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(detailedStatus())),
      http.post('/api/v1/providers/:id/test', ({ params }) => {
        tested = String(params['id']);
        return HttpResponse.json({ status: 'ok', detail: '', checked_at: null });
      }),
    );
    const { user } = renderApp('/status/console');
    await waitFor(() => expect(providerCells()).toHaveLength(2));
    fireEvent.contextMenu(provider('local'));
    await user.click(await screen.findByRole('menuitem', { name: 'Test provider' }));
    await waitFor(() => expect(tested).toBe('local'));
    expect(await screen.findByText('Test of Locale: Operational')).toBeInTheDocument();
  });

  it('offers only the link to Modelli to a member who cannot manage providers', async () => {
    serve(detailedStatus({ detailed: true }), [...MEMBER, 'settings.manage']);
    renderApp('/status/console');
    await waitFor(() => expect(providerCells()).toHaveLength(2));
    fireEvent.contextMenu(provider('claude'));
    expect(await screen.findByRole('menuitem', { name: 'Open details' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Test provider' })).toBeNull();
  });
});
