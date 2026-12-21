import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeStatus } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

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
    expect(navLabels()).toEqual(['Sessioni', 'Risorse', 'Entità', 'Modelli', 'Team', 'Stato']);
  });

  it('hides Sessioni, Modelli and Team from someone who only reads documents', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/risorse');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    expect(navLabels()).toEqual(['Risorse', 'Entità', 'Stato']);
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
    server.use(http.get('/api/v1/status', () => HttpResponse.json(makeStatus())));
    renderApp('/sessioni');
    const links = await hexagons();
    expect(links).toHaveLength(3);
    links.forEach((link) => expect(link).toHaveAttribute('href', '/stato'));
    expect(links.map((l) => l.getAttribute('data-module'))).toEqual([
      'casper',
      'melchior',
      'balthasar',
    ]);
    await waitFor(async () => {
      const current = await hexagons();
      expect(current[1]).toHaveTextContent('Melchior');
      expect(current[1]).toHaveTextContent('Operativo');
    });
  });

  it('takes each module from GET /status, in one request', async () => {
    mockAuthServer(makeMe());
    let calls = 0;
    server.use(
      http.get('/api/v1/status', () => {
        calls += 1;
        return HttpResponse.json(
          makeStatus({ melchior: { status: 'degraded' }, balthasar: { status: 'down' } }),
        );
      }),
    );
    renderApp('/sessioni');
    await waitFor(async () => {
      const links = await hexagons();
      expect(links[0]).toHaveTextContent('Operativo');
      expect(links[1]).toHaveTextContent('Degradato');
      expect(links[2]).toHaveTextContent('Fermo');
    });
    expect(calls).toBe(1);
  });

  it('shows every module as unknown when the status call fails', async () => {
    mockAuthServer(makeMe());
    server.use(
      http.get('/api/v1/status', () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    renderApp('/risorse');
    await waitFor(async () => {
      const links = await hexagons();
      links.forEach((link) => expect(link).toHaveTextContent('Sconosciuto'));
    });
  });
});

describe('sidebar mark', () => {
  it('shows the compact M, still named MAGI, when the sidebar is collapsed', async () => {
    mockAuthServer(makeMe());
    window.localStorage.setItem('magi.sidebar.collapsed', '1');
    renderApp('/sessioni');
    const home = await screen.findByRole('link', { name: 'MAGI' });
    expect(home).toHaveTextContent('M');
    expect(home.querySelector('[aria-hidden="true"]')).toHaveTextContent('M');
  });
});
