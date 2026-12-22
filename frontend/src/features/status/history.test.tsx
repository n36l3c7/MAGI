import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { buildModules } from './board';
import { fitReadouts, type ReadBlock } from './consoleLayout';
import { detailedStatus } from './testing';

const window = (percent: number | null, unknown = 0) => ({
  percent,
  operational_seconds: 0,
  degraded_seconds: 0,
  down_seconds: 0,
  unknown_seconds: unknown,
});

function serve() {
  const body = detailedStatus();
  body.casper.details = {
    ...body.casper.details,
    answers_in_progress: 2,
    disk: { total_bytes: 100 * 1024 ** 3, free_bytes: 12 * 1024 ** 3 },
    uptime: { '24h': window(99.9), '7d': window(null, 604800), '30d': window(100, 7200) },
  };
  const modules: (string | null)[] = [];
  mockAuthServer(makeMe({ permissions: ['sessions.use', 'providers.manage'] }));
  server.use(
    http.get('/api/v1/status', () => HttpResponse.json(body)),
    http.get('/api/v1/status/history', ({ request }) => {
      modules.push(new URL(request.url).searchParams.get('module'));
      return HttpResponse.json({
        total: 7,
        items: [
          {
            id: 1,
            at: '2026-12-22T09:00:00Z',
            module: 'balthasar',
            check_name: 'provider:local',
            from_state: 'operational',
            to_state: 'down',
            detail: 'connection refused',
          },
        ],
      });
    }),
  );
  return modules;
}

describe('uptime and history', () => {
  it('writes the three periods, never an unknown one as up', async () => {
    serve();
    renderApp('/stato');
    const uptime = await screen.findByRole('group', { name: 'Disponibilità' });
    expect(uptime).toHaveTextContent('24 ore99,9%');
    expect(uptime).toHaveTextContent('7 giorninon noto');
    expect(uptime).toHaveTextContent('100% (non noto per 2 h)');
    expect(screen.getByText('Risposte in corso')).toBeInTheDocument();
    expect(screen.getByText(/12.* liberi su 100/)).toBeInTheDocument();
  });

  it('leads with "non noto" when most of a period was not observed', async () => {
    const body = detailedStatus();
    body.casper.details = {
      ...body.casper.details,
      uptime: { '24h': window(100, 80000), '7d': window(99, 100), '30d': window(null, 2592000) },
    };
    body.melchior.details = {
      ...body.melchior.details,
      reranker: { enabled: true, model: 'reranker-x', state: 'unavailable', note: null },
    };
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'providers.manage'] }));
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(body)),
      http.get('/api/v1/status/history', () => HttpResponse.json({ total: 0, items: [] })),
    );
    renderApp('/stato');
    const uptime = await screen.findByRole('group', { name: 'Disponibilità' });
    expect(uptime).toHaveTextContent('24 orenon noto (100% sul tempo noto, non noto per 22 h)');
    expect(screen.getByText('Riordino dei risultati (rerank)')).toBeInTheDocument();
    expect(screen.getByText('reranker-x')).toBeInTheDocument();
    // The boards (console included) take their line from the same rule.
    expect(buildModules(body)[0]!.uptime).toBe('24h non noto (100% sul noto)');
  });

  it('lists the changes of state and filters by module from the context menu', async () => {
    const modules = serve();
    const { user } = renderApp('/stato');
    const list = await screen.findByRole('list', { name: 'Cambi di stato, dal più recente' });
    const row = within(list).getByRole('listitem');
    expect(row).toHaveTextContent('Provider Locale');
    expect(row).toHaveTextContent('Operativo');
    expect(row).toHaveTextContent('Fermo');
    expect(screen.getByText('1 di 7 cambi di stato')).toBeInTheDocument();
    fireEvent.contextMenu(row);
    await user.click(screen.getByRole('menuitem', { name: 'Mostra solo Balthasar' }));
    await waitFor(() => expect(modules).toContain('balthasar'));
  });
});

describe('console read-outs on one line', () => {
  const blocks: ReadBlock[] = [
    {
      id: 'tlp',
      title: 'Politica TLP',
      rows: [
        {
          id: 'a',
          label: 'TLP:AMBER+STRICT',
          value: 'locali e fidati',
          short: { label: 'AMBER+S', value: 'loc+fid' },
        },
      ],
    },
    {
      id: 'instance',
      title: 'Istanza',
      rows: [
        { id: 'b', label: 'Errori', value: '0' },
        { id: 'c', label: 'Risposte in corso con etichetta lunga', value: '1', optional: true },
      ],
    },
    {
      id: 'wide',
      title: 'Troppo largo',
      rows: [{ id: 'd', label: 'Una etichetta che non entra', value: 'nemmeno il valore' }],
    },
  ];

  it('uses the compact form, gives up optional rows and drops what cannot fit', () => {
    const placed = fitReadouts({ x: 0, y: 0, width: 163, height: 400 }, blocks, 1.2);
    expect(placed.map((b) => b.id)).toEqual(['tlp', 'instance']);
    expect(placed[0]!.rows[0]).toMatchObject({
      label: 'AMBER+S',
      value: 'loc+fid',
      stacked: false,
    });
    expect(placed[1]!.rows.map((r) => r.id)).toEqual(['b']);
  });
});
