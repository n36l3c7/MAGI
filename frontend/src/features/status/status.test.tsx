import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { queryKeys } from '../../api/keys';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeStatus } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const DETAILED = makeStatus({
  detailed: true,
  casper: {
    details: {
      database: 'ok',
      version: '0.8.0',
      migrations: { current: '0008', head: '0008', up_to_date: true },
    },
  },
  melchior: {
    status: 'degraded',
    label: 'Indexing is falling behind',
    details: {
      embedding: {
        model: 'multilingual-e5-base',
        dimension: 768,
        recorded_model: 'multilingual-e5-base',
        state: 'loaded',
      },
      indexer: { enabled: true, alive: true },
      scope: 'shared_and_own',
      queue: { pending: 7, indexing: 1, oldest_pending_age_seconds: 600 },
      documents: { total: 120, ready: 110, error: 2 },
    },
  },
  balthasar: {
    details: {
      providers: [
        {
          id: 'claude',
          display_name: 'Claude',
          kind: 'claude',
          configured: true,
          status: 'ok',
          detail: '',
          checked_at: '2026-12-21T10:10:00Z',
        },
        {
          id: 'gemini',
          display_name: 'Gemini',
          kind: 'gemini',
          configured: true,
          status: 'down',
          detail: 'timeout',
          checked_at: null,
        },
      ],
    },
  },
});

function main() {
  return within(screen.getByRole('main'));
}

describe('Stato page', () => {
  it('shows the three modules, the verdict and the time of the check', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    server.use(http.get('/api/v1/status', () => HttpResponse.json(makeStatus())));
    renderApp('/stato');
    expect(
      await screen.findByRole('heading', { name: 'Sistema operativo', level: 2 }),
    ).toBeInTheDocument();
    const page = main();
    expect(page.getByRole('heading', { name: /Casper\s*Operativo/ })).toBeInTheDocument();
    expect(page.getByRole('heading', { name: /Melchior\s*Operativo/ })).toBeInTheDocument();
    expect(page.getByRole('heading', { name: /Balthasar\s*Operativo/ })).toBeInTheDocument();
    expect(page.getByText('L’API e il database funzionano.')).toBeInTheDocument();
    expect(page.getByText(/Controllato alle/)).toBeInTheDocument();
    expect(page.queryByRole('alert')).toBeNull();
  });

  it('without detail rights shows no details, only a note', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    server.use(http.get('/api/v1/status', () => HttpResponse.json(makeStatus())));
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    expect(main().queryByText('Database')).toBeNull();
    expect(main().getByText(/I dettagli sono riservati/)).toBeInTheDocument();
  });

  it('with detail rights shows Casper, Melchior and Balthasar details', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'providers.manage'] }));
    server.use(http.get('/api/v1/status', () => HttpResponse.json(DETAILED)));
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema degradato' });
    const page = main();
    // Casper
    expect(page.getByText('raggiungibile')).toBeInTheDocument();
    expect(page.getByText('0.8.0')).toBeInTheDocument();
    expect(page.getByText('aggiornate')).toBeInTheDocument();
    // Melchior
    expect(page.getByText('multilingual-e5-base (768)')).toBeInTheDocument();
    expect(page.getByText('caricato')).toBeInTheDocument();
    expect(page.getByText('in esecuzione')).toBeInTheDocument();
    expect(page.queryByText('Ultimo segnale')).toBeNull();
    expect(page.getByText('7')).toBeInTheDocument();
    expect(page.getByText('120')).toBeInTheDocument();
    expect(page.getByText('L’indicizzazione è in ritardo.')).toBeInTheDocument();
    expect(page.getByText(/documenti condivisi e i tuoi/)).toBeInTheDocument();
    // Balthasar
    expect(page.getByText('Claude')).toBeInTheDocument();
    expect(page.getByText('Gemini')).toBeInTheDocument();
    expect(page.getByText('timeout')).toBeInTheDocument();
    expect(page.getByText(/Ultimo controllo: mai/)).toBeInTheDocument();
  });

  it('shows the striped warning band only when the system is critical', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    server.use(
      http.get('/api/v1/status', () =>
        HttpResponse.json(
          makeStatus({
            critical: true,
            balthasar: { status: 'down', label: 'No model provider is usable' },
          }),
        ),
      ),
    );
    renderApp('/stato');
    const band = await screen.findByRole('alert');
    expect(band).toHaveTextContent('Avviso critico');
    expect(screen.getByRole('heading', { name: 'Sistema fermo' })).toBeInTheDocument();
    expect(main().getByText('Nessun provider di modelli è utilizzabile.')).toBeInTheDocument();
  });

  it('degraded without critical flag has no band', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    server.use(
      http.get('/api/v1/status', () =>
        HttpResponse.json(makeStatus({ melchior: { status: 'degraded' } })),
      ),
    );
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema degradato' });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows everything as unknown, with a written message, when the call fails', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(errorBody('boom'), { status: 500 })),
    );
    renderApp('/stato');
    expect(
      await screen.findByText('Impossibile leggere lo stato del sistema.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Stato non disponibile' })).toBeInTheDocument();
    expect(main().getByRole('heading', { name: /Casper\s*Sconosciuto/ })).toBeInTheDocument();
    expect(main().getByRole('heading', { name: /Balthasar\s*Sconosciuto/ })).toBeInTheDocument();
  });

  it('feeds the sidebar hexagons from the same single query and refreshes on demand', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    let calls = 0;
    server.use(
      http.get('/api/v1/status', () => {
        calls += 1;
        return HttpResponse.json(
          makeStatus(
            calls === 1
              ? {}
              : { casper: { status: 'down', label: 'The database is not reachable' } },
          ),
        );
      }),
    );
    const { user, client } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    const region = screen.getByRole('region', { name: 'Stato del sistema' });
    expect(within(region).getAllByRole('link')[0]).toHaveTextContent('Operativo');
    expect(calls).toBe(1);

    await user.click(main().getByRole('button', { name: 'Aggiorna ora' }));
    await screen.findByRole('heading', { name: 'Sistema fermo' });
    // The sidebar followed the page: one cache entry, one source of truth.
    await waitFor(() => expect(within(region).getAllByRole('link')[0]).toHaveTextContent('Fermo'));
    expect(calls).toBe(2);

    // Auto-refresh every 30 s on that one shared query.
    const query = client.getQueryCache().find({ queryKey: queryKeys.status });
    expect(query?.observers.length).toBeGreaterThanOrEqual(2);
    const interval = query?.observers[0]?.options.refetchInterval;
    expect(interval).toBe(30_000);
  });
});
