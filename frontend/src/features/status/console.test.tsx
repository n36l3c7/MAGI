import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';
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

afterEach(() => {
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

describe('Console view: drawing', () => {
  it('draws one numbered indicator per real check, the triad and the provider cells', async () => {
    serve(detailedStatus({ critical: false }), [...MEMBER, 'providers.manage']);
    renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    await waitFor(() => expect(board().querySelectorAll('[data-indicator]')).toHaveLength(8));
    expect(inBoard().getByText('01')).toBeInTheDocument();
    expect(inBoard().getByText('Database')).toBeInTheDocument();
    expect(board().querySelectorAll('[data-module]')).toHaveLength(3);
    expect(board().querySelectorAll('[data-provider]')).toHaveLength(2);
    expect(inBoard().getAllByText('Fermo').length).toBeGreaterThan(0);
    // The text alternative lists the same checks.
    expect(screen.getByRole('list', { name: 'Controlli' })).toBeInTheDocument();
  });

  it('shows the real failure reason in an alert box, and hazard stripes only when critical', async () => {
    serve(
      makeStatus({
        balthasar: { status: 'down', label: 'No model provider is usable' },
      }),
    );
    const first = renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    await waitFor(() => expect(board().querySelector('[data-alert]')).not.toBeNull());
    expect(inBoard().getByText('Nessun provider di modelli è utilizzabile.')).toBeInTheDocument();
    expect(board().querySelector('pattern')).not.toBeNull();
    expect(board().querySelectorAll('rect[fill="url(#console-hazard)"]')).toHaveLength(0);
    first.unmount();

    serve(
      makeStatus({
        critical: true,
        balthasar: { status: 'down', label: 'No model provider is usable' },
      }),
    );
    renderApp('/stato/console');
    await waitFor(() =>
      expect(board().querySelectorAll('rect[fill="url(#console-hazard)"]').length).toBe(2),
    );
  });

  it('has neither alert box nor stripes when everything works', async () => {
    serve(makeStatus());
    renderApp('/stato/console');
    await screen.findByRole('heading', { name: 'Vista console' });
    await waitFor(() => expect(inBoard().getAllByText('Operativo').length).toBeGreaterThan(0));
    expect(board().querySelector('[data-alert]')).toBeNull();
    expect(board().querySelectorAll('rect[fill="url(#console-hazard)"]')).toHaveLength(0);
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
    await waitFor(() => expect(board().querySelectorAll('[data-provider]')).toHaveLength(2));
    expect(board().querySelector('[data-provider="local"]')).toHaveTextContent('Locale');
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
    await waitFor(() => expect(board().querySelectorAll('[data-provider]')).toHaveLength(2));
    fireEvent.contextMenu(board().querySelector('[data-provider="local"]') as Element);
    await user.click(await screen.findByRole('menuitem', { name: 'Prova il provider' }));
    await waitFor(() => expect(tested).toBe('local'));
    expect(await screen.findByText('Prova di Locale: Operativo')).toBeInTheDocument();
  });

  it('offers only the link to Modelli to a member who cannot manage providers', async () => {
    serve(detailedStatus({ detailed: true }), [...MEMBER, 'settings.manage']);
    renderApp('/stato/console');
    await waitFor(() => expect(board().querySelectorAll('[data-provider]')).toHaveLength(2));
    fireEvent.contextMenu(board().querySelector('[data-provider="claude"]') as Element);
    expect(await screen.findByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Prova il provider' })).toBeNull();
  });
});
