import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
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

const board = () => document.querySelector('svg[role="img"]') as SVGSVGElement;
const inBoard = () => within(board() as unknown as HTMLElement);

const indicators = () => document.querySelectorAll('[data-indicator]');
const providerCells = () => document.querySelectorAll('[data-provider]');
const provider = (id: string) => document.querySelector(`[data-provider="${id}"]`) as Element;

const TLP = { clear: 'any', green: 'any', amber: 'trusted', amber_strict: 'local', red: 'local' };

beforeEach(() => {
  server.use(
    http.get('/api/v1/collections', () => HttpResponse.json([])),
    http.get('/api/v1/tlp-policy', () => HttpResponse.json(TLP)),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Console view: navigation', () => {
  it('opens from Stato, outside the sidebar shell, and goes back with the button', async () => {
    serve(makeStatus());
    const { user, router } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    expect(screen.getByRole('region', { name: 'Stato del sistema' })).toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: 'Vista console' }));
    expect(
      await screen.findByRole('heading', { name: 'Vista console', level: 1 }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/stato/console');
    expect(screen.queryByRole('region', { name: 'Stato del sistema' })).toBeNull();

    await user.click(screen.getByRole('link', { name: 'Torna a Stato' }));
    expect(await screen.findByRole('heading', { name: 'Stato', level: 1 })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/stato');
  });

  it('goes back with Esc', async () => {
    serve(makeStatus());
    const { user, router } = renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    await user.keyboard('{Escape}');
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato'));
  });

  it('stays behind the auth guard', async () => {
    mockAuthServer();
    const { router } = renderApp('/stato/console');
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
    const { user } = renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    await waitFor(() => expect(calls).toBe(1));
    await user.keyboard('r');
    await waitFor(() => expect(calls).toBe(2));
  });

  it('offers full screen only where the browser supports it', async () => {
    serve(makeStatus());
    const { unmount } = renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    expect(screen.queryByRole('button', { name: 'Schermo intero' })).toBeNull();
    unmount();

    Object.defineProperty(document, 'fullscreenEnabled', { value: true, configurable: true });
    const request = vi.fn(() => Promise.resolve());
    Element.prototype.requestFullscreen = request;
    try {
      const { user } = renderApp('/stato/console');
      await user.click(await screen.findByRole('button', { name: 'Schermo intero' }));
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
    renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    await waitFor(() => expect(indicators()).toHaveLength(8));
    const checks = screen.getByRole('list', { name: 'Controlli' });
    expect(within(checks).getByText('01')).toBeInTheDocument();
    expect(within(checks).getByText('Database')).toBeInTheDocument();
    expect(within(checks).getAllByText('Fermo').length).toBeGreaterThan(0);
    expect(board().querySelectorAll('[data-module]')).toHaveLength(3);
    expect(providerCells()).toHaveLength(2);
    expect(screen.getByText('0.10.0')).toBeInTheDocument();
    expect(screen.getByText('118 su 120')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Politica TLP' })).toBeInTheDocument();
    // Neither permission: no usage block and no events block.
    expect(screen.queryByRole('heading', { name: 'Consumi del mese' })).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Ultimi eventi' })).toBeNull();
  });

  it('shows collections, month usage and the last events to whoever may read them', async () => {
    serve(makeStatus(), [...MEMBER, 'usage.read', 'audit.read']);
    server.use(
      http.get('/api/v1/collections', () =>
        HttpResponse.json([
          {
            id: 'c1',
            name: 'Runbook',
            allowed_providers: [],
            document_count: 7,
            archived_at: null,
          },
        ]),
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
    renderApp('/stato/console');
    expect(await screen.findByText('Runbook')).toBeInTheDocument();
    expect(screen.getByText('7 doc.')).toBeInTheDocument();
    expect(await screen.findByText('42')).toBeInTheDocument();
    expect(await screen.findByText('document.update')).toBeInTheDocument();
  });

  it('fills the screen with a grid, with no fixed aspect ratio around it', async () => {
    serve(makeStatus());
    renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    expect(board()).toHaveAttribute('preserveAspectRatio', 'xMidYMid meet');
    const css = readFileSync(join(__dirname, 'ConsolePage.module.css'), 'utf8');
    expect(css).toMatch(/height:\s*100dvh/);
    expect(css).toMatch(
      /grid-template-columns:\s*minmax\(18rem, 1fr\) minmax\(0, 2\.2fr\) minmax\(18rem, 1fr\)/,
    );
    expect(css).not.toMatch(/aspect-ratio|\*\s*1000\s*\/\s*600/);
  });

  it('shows the real failure reason, with the hazard stripes only when critical', async () => {
    const down = { status: 'down' as const, label: 'No model provider is usable' };
    serve(makeStatus({ balthasar: down }));
    const first = renderApp('/stato/console');
    await waitFor(() => expect(document.querySelector('[data-alert]')).not.toBeNull());
    expect(
      screen.getByText('Nessun provider di modelli è utilizzabile.', { exact: false }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
    first.unmount();

    serve(makeStatus({ critical: true, balthasar: down }));
    renderApp('/stato/console');
    expect(await screen.findByRole('alert')).toHaveTextContent('Balthasar');
  });

  it('says there is no alert when everything works', async () => {
    serve(makeStatus());
    renderApp('/stato/console');
    expect(await screen.findByText('Nessun avviso attivo')).toBeInTheDocument();
    expect(document.querySelector('[data-alert]')).toBeNull();
  });

  it('draws neutral shapes with a written message when the call fails', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(http.get('/api/v1/status', () => HttpResponse.json({}, { status: 500 })));
    renderApp('/stato/console');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Impossibile leggere lo stato del sistema.',
    );
    expect(board()).toHaveAccessibleName('Quadro dello stato del sistema: stato non disponibile');
    expect(inBoard().getAllByText('Sconosciuto').length).toBeGreaterThan(0);
  });

  it('lists providers from GET /providers for members without details', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(makeStatus())),
      http.get('/api/v1/providers', () =>
        HttpResponse.json([
          makeProvider({ id: 'claude', display_name: 'Claude' }),
          makeProvider({
            id: 'local',
            display_name: 'Locale',
            health: { status: 'down', detail: 'timeout' },
          }),
        ]),
      ),
    );
    renderApp('/stato/console');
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
    renderApp('/stato/console');
    await screen.findByText('Nessun avviso attivo');
  }

  it('counts down and refetches every 30 seconds, showing the last update', async () => {
    await open();
    expect(calls).toBe(1);
    expect(screen.getByText(/ultimo aggiornamento \d\d:\d\d:\d\d/)).toBeInTheDocument();
    await advance(10_000);
    expect(countdown()).toHaveTextContent(/tra (19|20) s/);
    await advance(21_000);
    await waitFor(() => expect(calls).toBe(2));
  });

  it('stops while paused, by button or `p`, and starts again', async () => {
    await open();
    fireEvent.click(screen.getByRole('button', { name: 'Pausa' }));
    expect(countdown()).toHaveTextContent('in pausa');
    await advance(90_000);
    expect(calls).toBe(1);
    fireEvent.keyDown(document.body, { key: 'p' });
    expect(screen.getByRole('button', { name: 'Pausa' })).toBeInTheDocument();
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
    fireEvent.click(screen.getByRole('button', { name: 'Aggiorna ora' }));
    await waitFor(() => expect(calls).toBe(2));
    expect(countdown()).toHaveTextContent('tra 30 s');
  });
});

describe('Console view: context menu', () => {
  it('opens on a module hexagon', async () => {
    serve(makeStatus());
    renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    fireEvent.contextMenu(board().querySelector('[data-module="melchior"]') as Element);
    expect(await screen.findByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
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
    const { user } = renderApp('/stato/console');
    await waitFor(() => expect(providerCells()).toHaveLength(2));
    fireEvent.contextMenu(provider('local'));
    await user.click(await screen.findByRole('menuitem', { name: 'Prova il provider' }));
    await waitFor(() => expect(tested).toBe('local'));
    expect(await screen.findByText('Prova di Locale: Operativo')).toBeInTheDocument();
  });

  it('offers only the link to Modelli to a member who cannot manage providers', async () => {
    serve(detailedStatus({ detailed: true }), [...MEMBER, 'settings.manage']);
    renderApp('/stato/console');
    await waitFor(() => expect(providerCells()).toHaveLength(2));
    fireEvent.contextMenu(provider('claude'));
    expect(await screen.findByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Prova il provider' })).toBeNull();
  });
});
