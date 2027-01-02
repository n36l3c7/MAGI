import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeStatus } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

function navLabels(): string[] {
  const nav = screen.getByRole('navigation', { name: 'Main navigation' });
  return within(nav)
    .getAllByRole('link')
    .map((a) => a.textContent ?? '');
}

describe('navigation', () => {
  it('shows every section to a user with all the permissions', async () => {
    mockAuthServer(
      makeMe({ permissions: ['sessions.use', 'documents.read_shared', 'users.manage'] }),
    );
    renderApp('/status');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    expect(navLabels()).toEqual(['Sessions', 'Resources', 'Entities', 'Models', 'Team', 'Status']);
  });

  it('hides Sessioni, Modelli and Team from someone who only reads documents', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/resources');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    expect(navLabels()).toEqual(['Resources', 'Entities', 'Status']);
  });

  it('hides Team without any administrative permission', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    renderApp('/status');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    expect(navLabels()).not.toContain('Team');
  });

  it('refuses a route the role does not allow, even when typed in the address bar', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/team');
    expect(
      await screen.findByRole('heading', { name: 'Access not allowed', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Team' })).toBeNull();
  });

  it('sends "/" to the first allowed section', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.write_own'] }));
    const { router } = renderApp('/');
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
  });

  it('says so when the role opens no section but Stato is still there', async () => {
    mockAuthServer(makeMe({ permissions: [] }));
    const { router } = renderApp('/');
    await waitFor(() => expect(router.state.location.pathname).toBe('/status'));
  });

  it('marks the current page and offers a skip link', async () => {
    mockAuthServer(makeMe());
    renderApp('/resources');
    const current = await screen.findByRole('link', { name: 'Resources', current: 'page' });
    expect(current).toHaveAttribute('href', '/resources');
    expect(screen.getByRole('link', { name: 'Skip to content' })).toHaveAttribute('href', '#main');
  });

  it('collapses and expands the sidebar, remembering the choice', async () => {
    mockAuthServer(makeMe());
    const { user } = renderApp('/sessions');
    const toggle = await screen.findByRole('button', { name: 'Collapse sidebar' });
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    await user.click(toggle);
    const expand = screen.getByRole('button', { name: 'Expand sidebar' });
    expect(expand).toHaveAttribute('aria-expanded', 'false');
    expect(window.localStorage.getItem('magi.sidebar.collapsed')).toBe('1');
    // Labels stay available to assistive technology.
    expect(screen.getByRole('link', { name: 'Sessions' })).toBeInTheDocument();
    await user.click(expand);
    expect(window.localStorage.getItem('magi.sidebar.collapsed')).toBe('0');
  });
});

describe('user menu', () => {
  it('shows the name and role and links to the account page', async () => {
    mockAuthServer(makeMe({ displayName: 'Giulia Bianchi', roleName: 'admin' }));
    const { user, router } = renderApp('/sessions');
    const trigger = await screen.findByRole('button', { name: 'User menu' });
    expect(trigger).toHaveTextContent('Giulia Bianchi');
    expect(trigger).toHaveTextContent('Role: admin');
    await user.click(trigger);
    await user.click(screen.getByRole('menuitem', { name: 'Account and security' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/account'));
  });
});

describe('status hexagons', () => {
  async function hexagons() {
    const region = await screen.findByRole('region', { name: 'System status' });
    return within(region).getAllByRole('link');
  }

  it('shows three hexagons, each a link to the Stato page with its name and a written state', async () => {
    mockAuthServer(makeMe());
    server.use(http.get('/api/v1/status', () => HttpResponse.json(makeStatus())));
    renderApp('/sessions');
    const links = await hexagons();
    expect(links).toHaveLength(3);
    links.forEach((link) => expect(link).toHaveAttribute('href', '/status'));
    expect(links.map((l) => l.getAttribute('data-module'))).toEqual([
      'casper',
      'melchior',
      'balthasar',
    ]);
    await waitFor(async () => {
      const current = await hexagons();
      expect(current[1]).toHaveTextContent('Melchior');
      expect(current[1]).toHaveTextContent('Operational');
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
    renderApp('/sessions');
    await waitFor(async () => {
      const links = await hexagons();
      expect(links[0]).toHaveTextContent('Operational');
      expect(links[1]).toHaveTextContent('Degraded');
      expect(links[2]).toHaveTextContent('Down');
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
    renderApp('/resources');
    await waitFor(async () => {
      const links = await hexagons();
      links.forEach((link) => expect(link).toHaveTextContent('Unknown'));
    });
  });
});

describe('sidebar mark', () => {
  it('shows the compact M, still named MAGI, when the sidebar is collapsed', async () => {
    mockAuthServer(makeMe());
    window.localStorage.setItem('magi.sidebar.collapsed', '1');
    renderApp('/sessions');
    const home = await screen.findByRole('link', { name: 'MAGI' });
    expect(home).toHaveTextContent('M');
    expect(home.querySelector('[aria-hidden="true"]')).toHaveTextContent('M');
  });
});

describe('sidebar context menus', () => {
  it('offers the widths and collapse on the resize handle', async () => {
    mockAuthServer(makeMe());
    renderApp('/sessions');
    fireEvent.contextMenu(await screen.findByRole('separator', { name: 'Resize sidebar' }));
    await screen.findByRole('menu', { name: 'Resize sidebar' });
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Default width',
      'Widest',
      'Narrowest',
      'Collapse sidebar',
    ]);
  });

  it('offers the actions of the user menu on the user button', async () => {
    mockAuthServer(makeMe());
    renderApp('/sessions');
    fireEvent.contextMenu(await screen.findByRole('button', { name: 'User menu' }));
    const menu = await screen.findByRole('menu', { name: 'User menu' });
    expect(within(menu).getByRole('menuitem', { name: 'Account and security' })).toBeVisible();
    expect(within(menu).getByRole('menuitem', { name: 'Sign out' })).toBeVisible();
  });
});
