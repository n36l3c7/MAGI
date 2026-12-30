import { mockAuthServer } from '../authServer';
import { makeMe } from '../fixtures';
import { renderApp } from '../render';
import { EDITOR_PERMISSIONS } from './fixtures';
import { mockResourcesServer } from './mockServer';

type Backend = ReturnType<typeof mockResourcesServer>;

/**
 * The whole app at `route`, signed in with `permissions`, against the in-memory resources
 * API. `setup` changes the backend state before the first request.
 */
export function renderResources(
  route = '/resources',
  permissions: string[] = EDITOR_PERMISSIONS,
  setup?: (backend: Backend) => void,
) {
  mockAuthServer(makeMe({ permissions }));
  const backend = mockResourcesServer(permissions);
  setup?.(backend);
  const app = renderApp(route);
  return { ...app, ...backend };
}
