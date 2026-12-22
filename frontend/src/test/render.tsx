import type { QueryClient } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { AppProviders, createQueryClient } from '../app/providers';
import { routes } from '../app/router';

export function testQueryClient(): QueryClient {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { retry: false, staleTime: 0, refetchOnWindowFocus: false },
  });
  return client;
}

/** The whole application at `route`, with real guards and a fresh cache. */
export function renderApp(route = '/', { boot = false }: { boot?: boolean } = {}) {
  const client = testQueryClient();
  const router = createMemoryRouter(routes, { initialEntries: [route] });
  const user = userEvent.setup();
  const utils = render(
    <AppProviders client={client} boot={boot}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return { ...utils, router, client, user };
}

/** A component inside providers and a memory router. */
export function renderWithProviders(ui: ReactElement, route = '/') {
  const client = testQueryClient();
  const user = userEvent.setup();
  const utils = render(
    <AppProviders client={client}>
      <MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>
    </AppProviders>,
  );
  return { ...utils, client, user };
}
