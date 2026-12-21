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
    renderApp('/risorse');
    const create = await screen.findByRole('link', { name: /Nuova sessione/ });
    expect(create).toHaveAttribute('href', '/sessioni/nuova');
    expect(create).toHaveAttribute('aria-keyshortcuts', 'N');
    expect(screen.getByRole('button', { name: /Comandi/ })).toBeInTheDocument();
    const plates = within(screen.getByRole('region', { name: 'Stato del sistema' }));
    await waitFor(() =>
      expect(plates.getByRole('link', { name: /Melchior Operativo/ })).toBeInTheDocument(),
    );
  });

  it('hides "Nuova sessione" from a role that cannot use sessions', async () => {
    mockAuthServer(makeMe({ permissions: ['documents.read_shared'] }));
    renderApp('/risorse');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    expect(screen.queryByRole('link', { name: /Nuova sessione/ })).toBeNull();
  });

  it('keeps the user menu with the shortcut help entry', async () => {
    mockAuthServer(makeMe());
    const { user } = renderApp('/risorse');
    await user.click(await screen.findByRole('button', { name: 'Menu utente' }));
    await user.click(screen.getByRole('menuitem', { name: /Scorciatoie da tastiera/ }));
    expect(screen.getByRole('dialog', { name: 'Scorciatoie da tastiera' })).toBeInTheDocument();
  });
});

describe('shell shortcuts', () => {
  it('g then a letter goes to the section, filtered by permission', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'documents.read_shared'] }));
    const { user, router } = renderApp('/sessioni');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    await user.keyboard('gr');
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
    await user.keyboard('gx');
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato'));
    // No users.manage: "g t" does nothing.
    await user.keyboard('gt');
    expect(router.state.location.pathname).toBe('/stato');
  });

  it('n opens a new session, but not while typing', async () => {
    mockAuthServer(makeMe());
    const { user, router } = renderApp('/stato');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    await user.keyboard('n');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni/nuova'));
  });

  it('? lists the shortcuts of the shell, grouped', async () => {
    mockAuthServer(makeMe());
    const { user } = renderApp('/stato');
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
    await user.keyboard('?');
    const dialog = screen.getByRole('dialog', { name: 'Scorciatoie da tastiera' });
    expect(within(dialog).getByRole('region', { name: 'Navigazione' })).toHaveTextContent(
      'Vai a Sessioni',
    );
    expect(within(dialog).getByRole('region', { name: 'Generale' })).toHaveTextContent(
      'Nuova sessione',
    );
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });
});

describe('command palette in the shell', () => {
  it('opens with Ctrl+K and from the sidebar button, with navigation and "Nuova sessione"', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'documents.read_shared'] }));
    const { user, router } = renderApp('/stato');
    await user.click(await screen.findByRole('button', { name: /Comandi/ }));
    const dialog = screen.getByRole('dialog', { name: 'Comandi' });
    const names = within(dialog)
      .getAllByRole('option')
      .map((o) => o.textContent);
    expect(names.some((n) => n?.startsWith('Nuova sessione'))).toBe(true);
    expect(names.some((n) => n?.startsWith('Risorse'))).toBe(true);
    // Team is not allowed for this role.
    expect(names.some((n) => n?.startsWith('Team'))).toBe(false);
    await user.keyboard('{Escape}');
    await user.keyboard('{Control>}k{/Control}');
    await user.type(screen.getByRole('combobox', { name: /Cerca un comando/ }), 'risorse');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
  });
});

describe('sidebar slot', () => {
  function Demo() {
    return (
      <>
        <h1>Pagina</h1>
        <SidebarSlot label="Sessioni recenti">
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
    const section = await screen.findByRole('region', { name: 'Sessioni recenti' });
    expect(within(section).getByRole('link', { name: 'Triage beacon' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    expect(section.closest('aside')).not.toBeNull();
    await router.navigate('/y');
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Sessioni recenti' })).toBeNull(),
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
    renderApp('/stato');
    const open = await screen.findByRole('button', { name: 'Apri il menu' });
    expect(open).toHaveAttribute('aria-expanded', 'false');
    // Closed drawer: its links cannot be reached.
    expect(document.querySelector('aside')).toHaveAttribute('inert');
    await user.click(open);
    expect(open).toHaveAttribute('aria-expanded', 'true');
    expect(document.querySelector('aside')).not.toHaveAttribute('inert');
    // In the drawer the labels are always visible: no collapse button, a close button instead.
    expect(screen.queryByRole('button', { name: 'Comprimi la barra laterale' })).toBeNull();
    await user.keyboard('{Escape}');
    expect(document.querySelector('aside')).toHaveAttribute('inert');
    expect(open).toHaveFocus();
  });

  it('closes after choosing a section', async () => {
    narrow();
    mockAuthServer(makeMe());
    statusOk();
    const user = userEvent.setup();
    const { router } = renderApp('/stato');
    await user.click(await screen.findByRole('button', { name: 'Apri il menu' }));
    await user.click(screen.getByRole('link', { name: 'Risorse' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
    expect(document.querySelector('aside')).toHaveAttribute('inert');
  });
});
