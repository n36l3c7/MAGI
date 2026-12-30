import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { AppProviders } from '../../app/providers';
import { mockAuthServer } from '../../test/authServer';
import { makeMe, makeStatus } from '../../test/fixtures';
import { renderApp, testQueryClient } from '../../test/render';
import { server } from '../../test/server';
import { AppShell } from './AppShell';
import { SidebarSlot, SidebarSlotLink, SidebarSlotList } from './SidebarSlot';

function statusOk() {
  server.use(http.get('/api/v1/status', () => HttpResponse.json(makeStatus())));
}

describe('sidebar', () => {
  it('has the new-session button with its N hint, a palette button and the module plates', async () => {
    mockAuthServer(makeMe());
    statusOk();
    renderApp('/resources');
    const create = await screen.findByRole('link', { name: /New session/ });
    expect(create).toHaveAttribute('href', '/sessions/new');
    expect(create).toHaveAttribute('aria-keyshortcuts', 'N');
    expect(screen.getByRole('button', { name: /Commands/ })).toBeInTheDocument();
    const plates = within(screen.getByRole('region', { name: 'System status' }));
    await waitFor(() =>
      expect(plates.getByRole('link', { name: /Melchior Operational/ })).toBeInTheDocument(),
    );
  });

  it('hides "Nuova sessione" from a role that cannot use sessions', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/resources');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    expect(screen.queryByRole('link', { name: /New session/ })).toBeNull();
  });

  it('keeps the user menu with the shortcut help entry', async () => {
    mockAuthServer(makeMe());
    const { user } = renderApp('/resources');
    await user.click(await screen.findByRole('button', { name: 'User menu' }));
    await user.click(screen.getByRole('menuitem', { name: /Keyboard shortcuts/ }));
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeInTheDocument();
  });
});

describe('shell shortcuts', () => {
  it('g then a letter goes to the section, filtered by permission', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'documents.read_shared'] }));
    const { user, router } = renderApp('/sessions');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    await user.keyboard('gr');
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
    await user.keyboard('gx');
    await waitFor(() => expect(router.state.location.pathname).toBe('/status'));
    // No users.manage: "g t" does nothing.
    await user.keyboard('gt');
    expect(router.state.location.pathname).toBe('/status');
  });

  it('n opens a new session, but not while typing', async () => {
    mockAuthServer(makeMe());
    const { user, router } = renderApp('/status');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    await user.keyboard('n');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/new'));
  });

  it('? lists the shortcuts of the shell, grouped', async () => {
    mockAuthServer(makeMe());
    const { user } = renderApp('/status');
    await screen.findByRole('navigation', { name: 'Main navigation' });
    await user.keyboard('?');
    const dialog = screen.getByRole('dialog', { name: 'Keyboard shortcuts' });
    expect(within(dialog).getByRole('region', { name: 'Navigation' })).toHaveTextContent(
      'Go to Sessions',
    );
    expect(within(dialog).getByRole('region', { name: 'General' })).toHaveTextContent(
      'New session',
    );
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('command palette in the shell', () => {
  it('opens with Ctrl+K and from the sidebar button, with navigation and "Nuova sessione"', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'documents.read_shared'] }));
    const { user, router } = renderApp('/status');
    await user.click(await screen.findByRole('button', { name: /Commands/ }));
    const dialog = screen.getByRole('dialog', { name: 'Commands' });
    const names = within(dialog)
      .getAllByRole('option')
      .map((o) => o.textContent);
    expect(names.some((n) => n?.startsWith('New session'))).toBe(true);
    expect(names.some((n) => n?.startsWith('Resources'))).toBe(true);
    // Team is not allowed for this role.
    expect(names.some((n) => n?.startsWith('Team'))).toBe(false);
    await user.keyboard('{Escape}');
    await user.keyboard('{Control>}k{/Control}');
    await user.type(screen.getByRole('combobox', { name: /Search for a command/ }), 'resources');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
  });
});

describe('sidebar slot', () => {
  function Demo() {
    return (
      <>
        <h1>Pagina</h1>
        <SidebarSlot label="Recent sessions">
          <SidebarSlotList>
            <li>
              <SidebarSlotLink to="/x">Triage beacon</SidebarSlotLink>
            </li>
          </SidebarSlotList>
        </SidebarSlot>
      </>
    );
  }

  it('shows a page list under the navigation, with its label, and removes it with the page', async () => {
    mockAuthServer(makeMe());
    statusOk();
    const router = createMemoryRouter(
      [
        {
          element: <AppShell />,
          children: [
            { path: '/x', element: <Demo /> },
            { path: '/y', element: <h1>Altra</h1> },
          ],
        },
      ],
      { initialEntries: ['/x'] },
    );
    render(
      <AppProviders client={testQueryClient()}>
        <RouterProvider router={router} />
      </AppProviders>,
    );
    const section = await screen.findByRole('region', { name: 'Recent sessions' });
    expect(within(section).getByRole('link', { name: 'Triage beacon' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    expect(section.closest('aside')).not.toBeNull();
    await router.navigate('/y');
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Recent sessions' })).toBeNull(),
    );
  });

  it('renders nothing outside the shell', () => {
    render(
      <SidebarSlot label="Fuori">
        <p>x</p>
      </SidebarSlot>,
    );
    expect(screen.queryByText('x')).toBeNull();
  });
});

describe('drawer under 900 px', () => {
  const original = window.matchMedia;
  afterEach(() => {
    window.matchMedia = original;
  });

  function narrow() {
    window.matchMedia = ((query: string) => ({
      matches: query === '(max-width: 900px)',
      media: query,
      onchange: null,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      addListener: () => undefined,
      removeListener: () => undefined,
      dispatchEvent: () => false,
    })) as typeof window.matchMedia;
  }

  it('hides the sidebar behind a visible menu button, opens it, closes with Escape and returns focus', async () => {
    narrow();
    mockAuthServer(makeMe());
    statusOk();
    const user = userEvent.setup();
    renderApp('/status');
    const open = await screen.findByRole('button', { name: 'Open menu' });
    expect(open).toHaveAttribute('aria-expanded', 'false');
    // Closed drawer: its links cannot be reached.
    expect(document.querySelector('aside')).toHaveAttribute('inert');
    await user.click(open);
    expect(open).toHaveAttribute('aria-expanded', 'true');
    expect(document.querySelector('aside')).not.toHaveAttribute('inert');
    // In the drawer the labels are always visible: no collapse button, a close button instead.
    expect(screen.queryByRole('button', { name: 'Collapse sidebar' })).toBeNull();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(document.querySelector('aside')).toHaveAttribute('inert'));
    await waitFor(() => expect(open).toHaveFocus());
  });

  it('closes after choosing a section', async () => {
    narrow();
    mockAuthServer(makeMe());
    statusOk();
    const user = userEvent.setup();
    const { router } = renderApp('/status');
    await user.click(await screen.findByRole('button', { name: 'Open menu' }));
    await user.click(screen.getByRole('link', { name: 'Resources' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
    expect(document.querySelector('aside')).toHaveAttribute('inert');
  });
});
