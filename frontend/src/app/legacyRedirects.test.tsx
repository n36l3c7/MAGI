import { waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../test/authServer';
import { ALL_PERMISSIONS, makeMe } from '../test/fixtures';
import { renderApp } from '../test/render';
import { legacyTarget } from './legacyPaths';

describe('legacy Italian addresses', () => {
  it('maps the old prefixes and keeps the rest of the path', () => {
    expect(legacyTarget('/sessioni/abc-1')).toBe('/sessions/abc-1');
    expect(legacyTarget('/sessioni/modelli')).toBe('/sessions/templates');
    expect(legacyTarget('/risorse/documenti/d9/stampa')).toBe('/resources/documents/d9/print');
    expect(legacyTarget('/stato/valutazione/esecuzioni/r1')).toBe('/status/evaluation/runs/r1');
    expect(legacyTarget('/sessions/abc-1')).toBeNull();
  });

  it('lands an old session address, with an id and a query string, on the new one', async () => {
    mockAuthServer(makeMe({ permissions: ALL_PERMISSIONS }));
    const { router } = renderApp('/sessioni/s-42?answer=m4');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/s-42'));
    expect(router.state.location.search).toBe('?answer=m4');
  });

  it('lands an old status console address on the new one', async () => {
    mockAuthServer(makeMe({ permissions: ALL_PERMISSIONS }));
    const { router } = renderApp('/stato/console');
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/console'));
  });

  it('lands an old templates address with its old query parameter on the new one', async () => {
    mockAuthServer(makeMe({ permissions: ALL_PERMISSIONS }));
    const { router } = renderApp('/sessioni/modelli?modello=t1');
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/templates'));
    expect(router.state.location.search).toBe('?modello=t1');
  });

  it('lands an old notifications address on the new one', async () => {
    mockAuthServer(makeMe({ permissions: ALL_PERMISSIONS }));
    const { router } = renderApp('/notifiche');
    await waitFor(() => expect(router.state.location.pathname).toBe('/notifications'));
  });
});
