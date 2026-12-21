import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { balthasarStatus } from './useSystemStatus';

function navLabels(): string[] {
  const nav = screen.getByRole('navigation', { name: 'Navigazione principale' });
  return within(nav)
    .getAllByRole('link')
    .map((a) => a.textContent ?? '');
}

describe('navigation', () => {
  it('shows every section to a user with all the permissions', async () => {
    mockAuthServer(
      makeMe({ permissions: ['sessions.use', 'documents.read_shared', 'users.manage'] }),
    );
    renderApp('/stato');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    expect(navLabels()).toEqual(['Sessioni', 'Risorse', 'Modelli', 'Team', 'Stato']);
  });

  it('hides Sessioni, Modelli and Team from someone who only reads documents', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/risorse');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    expect(navLabels()).toEqual(['Risorse', 'Stato']);
  });

  it('hides Team without any administrative permission', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    renderApp('/stato');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    expect(navLabels()).not.toContain('Team');
  });

  it('refuses a route the role does not allow, even when typed in the address bar', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/team');
    expect(
      await screen.findByRole('heading', { name: 'Accesso non consentito', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Team' })).toBeNull();
  });

  it('sends "/" to the first allowed section', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.write_own'] }));
    const { router } = renderApp('/');
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
  });

  it('says so when the role opens no section but Stato is still there', async () => {
    mockAuthServer(makeMe({ permissions: [] }));
    const { router } = renderApp('/');
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato'));
  });

  it('marks the current page and offers a skip link', async () => {
    mockAuthServer(makeMe());
    renderApp('/risorse');
    const current = await screen.findByRole('link', { name: 'Risorse', current: 'page' });
    expect(current).toHaveAttribute('href', '/risorse');
    expect(screen.getByRole('link', { name: 'Vai al contenuto' })).toHaveAttribute('href', '#main');
  });

  it('collapses and expands the sidebar, remembering the choice', async () => {
    mockAuthServer(makeMe());
    const { user } = renderApp('/sessioni');
    const toggle = await screen.findByRole('button', { name: 'Comprimi la barra laterale' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await user.click(toggle);
    const expand = screen.getByRole('button', { name: 'Espandi la barra laterale' });
    expect(expand).toHaveAttribute('aria-expanded', 'false');
    expect(window.localStorage.getItem('magi.sidebar.collapsed')).toBe('1');
    // Labels stay available to assistive technology.
    expect(screen.getByRole('link', { name: 'Sessioni' })).toBeInTheDocument();
    await user.click(expand);
    expect(window.localStorage.getItem('magi.sidebar.collapsed')).toBe('0');
  });
});

describe('user menu', () => {
  it('shows the name and role and links to the account page', async () => {
    mockAuthServer(makeMe({ displayName: 'Giulia Bianchi', roleName: 'admin' }));
    const { user, router } = renderApp('/sessioni');
    const trigger = await screen.findByRole('button', { name: 'Menu utente' });
    expect(trigger).toHaveTextContent('Giulia Bianchi');
    expect(trigger).toHaveTextContent('Ruolo: admin');
    await user.click(trigger);
    await user.click(screen.getByRole('menuitem', { name: 'Account e sicurezza' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/account'));
  });
});

describe('status hexagons', () => {
  async function hexagons() {
    const region = await screen.findByRole('region', { name: 'Stato del sistema' });
    return within(region).getAllByRole('link');
  }

  it('shows three hexagons, each a link to the Stato page with its name and a written state', async () => {
    mockAuthServer(makeMe());
    renderApp('/sessioni');
    const links = await hexagons();
    expect(links).toHaveLength(3);
    links.forEach((link) => expect(link).toHaveAttribute('href', '/stato'));
    expect(links.map((l) => l.getAttribute('data-module'))).toEqual([
      'casper',
      'melchior',
      'balthasar',
    ]);
    // Melchior has no status source yet: the word says so.
    expect(links[1]).toHaveTextContent('Melchior');
    expect(links[1]).toHaveTextContent('Sconosciuto');
  });

  it('derives Casper from /health/ready and Balthasar from the providers', async () => {
    mockAuthServer(makeMe());
    renderApp('/sessioni');
    await waitFor(async () => {
      const links = await hexagons();
      expect(links[0]).toHaveTextContent('Operativo');
      expect(links[2]).toHaveTextContent('Operativo');
    });
  });

  it('reports Casper as down when /health/ready answers 503', async () => {
    mockAuthServer(makeMe());
    server.use(
      http.get('/health/ready', () =>
        HttpResponse.json({ status: 'unavailable' }, { status: 503 }),
      ),
    );
    renderApp('/sessioni');
    await waitFor(async () => expect((await hexagons())[0]).toHaveTextContent('Fermo'));
  });

  it('reports Balthasar as down when no provider is usable', async () => {
    mockAuthServer(makeMe());
    server.use(
      http.get('/api/v1/providers', () =>
        HttpResponse.json([
          makeProvider({ enabled: false }),
          makeProvider({ id: 'x', configured: false }),
        ]),
      ),
    );
    renderApp('/sessioni');
    await waitFor(async () => expect((await hexagons())[2]).toHaveTextContent('Fermo'));
  });

  it('reports Balthasar as unknown when the user may not list providers', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    server.use(
      http.get('/api/v1/providers', () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    renderApp('/risorse');
    await waitFor(async () => expect((await hexagons())[2]).toHaveTextContent('Sconosciuto'));
  });
});

describe('balthasarStatus', () => {
  const ok = makeProvider();
  it('is operational with one healthy provider, even if another is down', () => {
    expect(
      balthasarStatus([makeProvider({ id: 'a', health: { status: 'down', detail: '' } }), ok]),
    ).toBe('operational');
  });
  it('ignores disabled and unconfigured providers', () => {
    expect(
      balthasarStatus([makeProvider({ enabled: false }), makeProvider({ configured: false })]),
    ).toBe('down');
  });
  it('is degraded when the usable providers are degraded', () => {
    expect(balthasarStatus([makeProvider({ health: { status: 'degraded', detail: '' } })])).toBe(
      'degraded',
    );
  });
  it('is down when the usable providers are down or unknown', () => {
    expect(balthasarStatus([makeProvider({ health: { status: 'down', detail: '' } })])).toBe(
      'down',
    );
    expect(balthasarStatus([makeProvider({ health: { status: 'unknown', detail: '' } })])).toBe(
      'down',
    );
  });
  it('is down without providers', () => {
    expect(balthasarStatus([])).toBe('down');
  });
});
