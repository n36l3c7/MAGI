import type { Me } from '../../api/types';
import { mockAuthServer } from '../authServer';
import { READER_PERMISSIONS, makeMe } from '../fixtures';
import { renderApp } from '../render';
import { mockSessionsBackend, type Backend } from './fakeBackend';

interface Options {
  backend?: Partial<Backend>;
  permissions?: string[];
  me?: Partial<Me>;
}

/** The whole app at a Sessions route, signed in, with the in-memory sessions API. */
export function renderSessions(route: string, options: Options = {}) {
  mockAuthServer({
    ...makeMe({ permissions: options.permissions ?? READER_PERMISSIONS }),
    ...options.me,
  });
  const backend = mockSessionsBackend(options.backend);
  const utils = renderApp(route);
  return { ...utils, backend };
}
