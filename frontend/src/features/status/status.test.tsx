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
const cards = () => within(screen.getByRole('group', { name: 'Dettagli dei moduli' }));
const board = () => document.querySelector('svg[aria-label]') as SVGSVGElement;
const alternative = () => within(screen.getByRole('list', { name: 'Stato dei moduli' }));

describe('Stato page: all operational', () => {
  it('draws the verdict in words, three panels and a text alternative', async () => {
    serve(makeStatus());
    renderApp('/stato');
    expect(
      await screen.findByRole('heading', { name: 'Sistema operativo', level: 2 }),
    ).toBeInTheDocument();
    expect(board()).toHaveAccessibleName(
      'Quadro dello stato del sistema: sistema operativo, 3 moduli su 3 operativi',
    );
    const drawing = within(board() as unknown as HTMLElement);
    expect(drawing.getByText('3 su 3 operativi')).toBeInTheDocument();
    expect(drawing.getAllByText('Operativo').length).toBeGreaterThanOrEqual(4); // 3 panels + stamp
    const items = alternative().getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent('Casper (Interfaccia): Operativo');
    expect(items[1]).toHaveTextContent('Melchior (Conoscenza): Operativo');
    expect(items[2]).toHaveTextContent('Balthasar (Modelli): Operativo');
    expect(items[0]).toHaveTextContent('L’API e il database funzionano.');
  });

  it('writes the time of the check under the tabs and has no stripe', async () => {
    serve(makeStatus());
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    expect(main().getByText(/controllo \d{2}:\d{2}:\d{2} · ogni 30 s/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows one equal card per module with the status word, in canonical order', async () => {
    serve(makeStatus());
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    const headings = cards()
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent);
    expect(headings).toEqual(['Casper', 'Melchior', 'Balthasar']);
    expect(cards().getAllByText('Operativo')).toHaveLength(3);
  });

  it('without detail rights shows only a note, no details', async () => {
    serve(makeStatus());
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    expect(main().queryByText('Database')).toBeNull();
    expect(main().getByText(/I dettagli sono riservati/)).toBeInTheDocument();
  });
});

describe('Stato page: with details', () => {
  it('fills the panels with real facts and the cards with the full details', async () => {
    const body = detailedStatus();
    body.balthasar.status = 'degraded';
    body.balthasar.label = 'Some model providers are not answering';
    body.verdict = 'degraded';
    serve(body, [...MEMBER, 'providers.manage']);
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema degradato' });
    const drawing = within(board() as unknown as HTMLElement);
    expect(drawing.getByText('Database raggiungibile')).toBeInTheDocument();
    expect(drawing.getByText('Provider 1/2 operativi')).toBeInTheDocument();
    expect(drawing.getByText('Locale: Fermo')).toBeInTheDocument();
    expect(drawing.getByText('0.10.0', { exact: false })).toBeInTheDocument();
    // Full details below
    expect(cards().getByText('raggiungibile')).toBeInTheDocument();
    expect(cards().getByText('multilingual-e5-base (768)')).toBeInTheDocument();
    expect(cards().getByText('in esecuzione')).toBeInTheDocument();
    expect(cards().getByText('connection refused')).toBeInTheDocument();
    expect(cards().getAllByText(/Ultimo controllo:/).length).toBe(2);
  });
});

describe('Stato page: degraded and down', () => {
  it('puts a degraded module first, with a stripe in its card only', async () => {
    serve(makeStatus({ melchior: { status: 'degraded', label: 'Indexing is falling behind' } }));
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema degradato' });
    const headings = cards()
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent);
    expect(headings).toEqual(['Melchior', 'Casper', 'Balthasar']);
    const alerts = screen.getAllByRole('alert');
    expect(alerts).toHaveLength(1);
    expect(alerts[0]).toHaveTextContent('Da controllare: L’indicizzazione è in ritardo.');
    expect(document.getElementById('status-card-melchior')).toContainElement(alerts[0]!);
    expect(main().getByText('2 su 3 operativi', { selector: 'p' })).toBeInTheDocument();
    expect(alternative().getAllByRole('listitem')[1]).toHaveTextContent(
      'Melchior (Conoscenza): Degradato',
    );
  });

  it('puts a down module first and adds the critical band when the system is critical', async () => {
    serve(
      makeStatus({
        critical: true,
        balthasar: { status: 'down', label: 'No model provider is usable' },
      }),
    );
    renderApp('/stato');
    expect(await screen.findByRole('heading', { name: 'Sistema fermo' })).toBeInTheDocument();
    const headings = cards()
      .getAllByRole('heading', { level: 3 })
      .map((h) => h.textContent);
    expect(headings[0]).toBe('Balthasar');
    const alerts = screen.getAllByRole('alert');
    expect(alerts.some((a) => a.textContent?.includes('Avviso critico'))).toBe(true);
    expect(
      alerts.some((a) => a.textContent?.includes('Nessun provider di modelli è utilizzabile.')),
    ).toBe(true);
    expect(alternative().getAllByRole('listitem')[2]).toHaveTextContent(
      'Balthasar (Modelli): Fermo',
    );
  });
});

describe('Stato page: loading and error', () => {
  it('draws neutral panels with a written message when the call fails', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(
      http.get('/api/v1/status', () => HttpResponse.json(errorBody('boom'), { status: 500 })),
    );
    renderApp('/stato');
    expect(
      await screen.findByText('Impossibile leggere lo stato del sistema.'),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: 'Stato non disponibile', level: 2 }),
    ).toBeInTheDocument();
    expect(board()).toHaveAccessibleName('Quadro dello stato del sistema: stato non disponibile');
    for (const item of alternative().getAllByRole('listitem')) {
      expect(item).toHaveTextContent('Sconosciuto');
    }
    expect(
      within(board() as unknown as HTMLElement).getAllByText('Sconosciuto').length,
    ).toBeGreaterThan(0);
  });

  it('draws neutral panels while the answer is on its way', async () => {
    mockAuthServer(makeMe({ permissions: MEMBER }));
    server.use(http.get('/api/v1/status', () => new Promise(() => undefined)));
    renderApp('/stato');
    await screen.findByRole('list', { name: 'Stato dei moduli' });
    expect(board()).toHaveAccessibleName('Quadro dello stato del sistema: stato non disponibile');
    expect(alternative().getAllByRole('listitem')[0]).toHaveTextContent(
      'Casper (Interfaccia): Sconosciuto',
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
    const { user, client } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    const region = screen.getByRole('region', { name: 'Stato del sistema' });
    expect(within(region).getAllByRole('link')[0]).toHaveTextContent('Operativo');

    await user.click(main().getByRole('button', { name: 'Aggiorna ora' }));
    await screen.findByRole('heading', { name: 'Sistema fermo' });
    await waitFor(() => expect(within(region).getAllByRole('link')[0]).toHaveTextContent('Fermo'));
    expect(calls).toBe(2);

    await user.keyboard('r');
    await waitFor(() => expect(calls).toBe(3));

    const query = client.getQueryCache().find({ queryKey: queryKeys.status });
    expect(query?.observers[0]?.options.refetchInterval).toBe(30_000);
  });

  it('opens the console view with `c`', async () => {
    serve(makeStatus());
    const { user, router } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    await user.keyboard('c');
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato/console'));
  });
});

describe('Stato page: context menu', () => {
  it('opens on right-click on a module card and goes to its details', async () => {
    serve(makeStatus());
    const { user } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    const card = document.getElementById('status-card-melchior') as HTMLElement;
    fireEvent.contextMenu(card);
    const item = await screen.findByRole('menuitem', { name: 'Apri i dettagli' });
    await user.click(item);
    expect(card).toHaveFocus();
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('opens with Shift+F10 on a focused card and offers Modelli for Balthasar', async () => {
    serve(makeStatus());
    const { user } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    const card = document.getElementById('status-card-balthasar') as HTMLElement;
    card.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Apri Modelli' })).toBeInTheDocument();
  });

  it('reaches a panel of the drawing by keyboard', async () => {
    serve(makeStatus());
    const { user } = renderApp('/stato');
    const panel = await screen.findByRole('group', { name: /^Casper: Operativo/ });
    (panel as HTMLElement).focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
  });

  it('opens on right-click on a panel of the drawing', async () => {
    serve(makeStatus());
    renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema operativo' });
    fireEvent.contextMenu(board().querySelector('[data-module="casper"]') as Element);
    expect(await screen.findByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
  });

  it('opens on a provider of the detail card and offers the test only with providers.manage', async () => {
    serve(detailedStatus(), [...MEMBER, 'providers.manage']);
    const { user } = renderApp('/stato');
    await screen.findByRole('heading', { name: 'Sistema degradato' }).catch(() => undefined);
    const item = (await screen.findByText('Locale', { selector: 'strong' })).closest(
      'li',
    ) as HTMLElement;
    item.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Prova il provider' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Apri i dettagli' })).toBeInTheDocument();
  });
});
