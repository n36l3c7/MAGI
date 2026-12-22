import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiKey, ApiKeyList } from '../../api/apiKeys';
import type { NotificationItem } from '../../api/notifications';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, makeRole, makeUser, page } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { notificationPath, notificationText } from '../notifications/labels';

const DAY = 86_400_000;
const iso = (offsetDays: number) => new Date(Date.now() + offsetDays * DAY).toISOString();
const SECRET = 'magi_ABCD1234_' + 'x'.repeat(43);
const PASSWORD = 'correct horse battery staple';
const CARLA_ID = '55555555-5555-4555-8555-555555555555';

const MEMBER = ['sessions.use', 'documents.read_shared', 'documents.write_own', 'api_keys.use'];
const ADMIN = [...ALL_PERMISSIONS, 'api_keys.use'];

const makeKey = (overrides: Partial<ApiKey> = {}): ApiKey => ({
  id: 'k1',
  name: 'Script notturno',
  public_id: 'AbCd1234',
  scopes: ['sessions.use'],
  created_at: iso(-10),
  expires_at: iso(40),
  last_used_at: null,
  last_used_ip: null,
  revoked_at: null,
  ...overrides,
});

interface Call {
  method: string;
  path: string;
  body: unknown;
}

interface World {
  keys: ApiKey[];
  userKeys: ApiKey[];
  max_days: number;
  max_keys: number;
  mfa_required: boolean;
  forbidden: string[];
  calls: Call[];
  createError: { status: number; code: string } | null;
}

let world: World;

function install(permissions: string[], overrides: Partial<World> = {}) {
  world = {
    keys: [],
    userKeys: [],
    forbidden: [
      'audit.read',
      'collections.manage',
      'providers.manage',
      'roles.manage',
      'settings.manage',
      'users.delete',
      'users.manage',
    ],
    max_days: 90,
    max_keys: 10,
    mfa_required: false,
    calls: [],
    createError: null,
    ...overrides,
  };
  mockAuthServer(makeMe({ permissions }));
  const list = (): ApiKeyList => ({
    items: world.keys,
    forbidden_scopes: world.forbidden,
    max_days: world.max_days,
    max_keys: world.max_keys,
    mfa_required: world.mfa_required,
    password_required: !world.mfa_required,
  });
  server.use(
    http.get('/api/v1/api-keys', () => HttpResponse.json(list())),
    http.post('/api/v1/api-keys', async ({ request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      world.calls.push({ method: 'POST', path: '/api-keys', body });
      if (world.createError) {
        return HttpResponse.json(errorBody(world.createError.code), {
          status: world.createError.status,
        });
      }
      const created = makeKey({ id: 'new', name: String(body['name']) });
      world.keys.push(created);
      return HttpResponse.json({ ...created, key: SECRET }, { status: 201 });
    }),
    http.delete('/api/v1/api-keys/:id', ({ params }) => {
      world.calls.push({ method: 'DELETE', path: `/api-keys/${String(params['id'])}`, body: null });
      const found = world.keys.find((k) => k.id === params['id']);
      if (found) found.revoked_at = new Date().toISOString();
      return new HttpResponse(null, { status: 204 });
    }),
    http.get('/api/v1/users', () =>
      HttpResponse.json(
        page([makeUser({ id: CARLA_ID, username: 'carla', display_name: 'Carla Neri' })]),
      ),
    ),
    http.get('/api/v1/roles', () => HttpResponse.json(page([makeRole()], { limit: 200 }))),
    http.get(`/api/v1/users/${CARLA_ID}/api-keys`, () =>
      HttpResponse.json({ items: world.userKeys }),
    ),
    http.delete(`/api/v1/users/${CARLA_ID}/api-keys/:kid`, ({ params }) => {
      world.calls.push({
        method: 'DELETE',
        path: `/users/${CARLA_ID}/api-keys/${String(params['kid'])}`,
        body: null,
      });
      const found = world.userKeys.find((k) => k.id === params['kid']);
      if (found) found.revoked_at = new Date().toISOString();
      return new HttpResponse(null, { status: 204 });
    }),
  );
}

const table = () => screen.findByRole('table', { name: 'Le tue chiavi API' });
const dialog = () => screen.findByRole('dialog');

beforeEach(() => {
  vi.restoreAllMocks();
});

describe('page and list', () => {
  it('lists every state with written labels', async () => {
    install(MEMBER, {
      keys: [
        makeKey({ id: 'a', name: 'Chiave A', last_used_at: iso(-1), last_used_ip: '10.0.0.5' }),
        makeKey({ id: 'b', name: 'In scadenza', expires_at: iso(3) }),
        makeKey({ id: 'c', name: 'Vecchia', expires_at: iso(-2) }),
        makeKey({ id: 'd', name: 'Tolta', revoked_at: iso(-1) }),
        makeKey({ id: 'e', name: 'Con ambiti', scopes: ['sessions.use', 'documents.read_shared'] }),
        makeKey({ id: 'f', name: 'Senza nulla', scopes: [] }),
      ],
    });
    renderApp('/profilo/chiavi');
    const t = await table();
    const row = (name: string) => within(t).getByRole('row', { name: new RegExp(name) });
    expect(
      within(row('Chiave A')).getByText('Attiva', { selector: 'span:not([class*=stacked])' }),
    ).toBeInTheDocument();
    expect(within(row('Chiave A')).getByText(/da 10\.0\.0\.5/)).toBeInTheDocument();
    expect(within(row('Chiave A')).getByText('magi_AbCd1234…')).toBeInTheDocument();
    expect(within(row('Chiave A')).getByText('scade tra 40 giorni')).toBeInTheDocument();
    expect(within(row('Senza nulla')).getByText('nessun permesso')).toBeInTheDocument();
    expect(within(row('In scadenza')).getByText('scade tra 3 giorni')).toBeInTheDocument();
    expect(within(row('In scadenza')).getByText('mai usata')).toBeInTheDocument();
    expect(within(row('Vecchia')).getByText('scaduta', { selector: 'span' })).toBeInTheDocument();
    expect(within(row('Vecchia')).getByText('Scaduta')).toBeInTheDocument();
    expect(within(row('Tolta')).getByText('Revocata')).toBeInTheDocument();
    expect(within(row('Con ambiti')).getByText('2 permessi')).toBeInTheDocument();
    // Revoked: no actions.
    expect(within(row('Tolta')).queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByText(/4 chiavi attive su 10/)).toBeInTheDocument();
  });

  it('shows an empty state and the usage example', async () => {
    install(MEMBER);
    renderApp('/profilo/chiavi');
    expect(await screen.findByRole('heading', { name: 'Nessuna chiave' })).toBeInTheDocument();
    expect(screen.getByTestId('api-key-example')).toHaveTextContent(
      `curl -H "Authorization: Bearer <chiave>" ${window.location.origin}/api/v1/sessions`,
    );
    expect(
      screen.getByText(
        /non può gestire utenti, ruoli, provider, impostazioni, collezioni.*altre chiavi/,
      ),
    ).toBeInTheDocument();
  });

  it('copies the example', async () => {
    install(MEMBER);
    const { user } = renderApp('/profilo/chiavi');
    await screen.findByRole('heading', { name: 'Nessuna chiave' });
    await user.click(screen.getByRole('button', { name: 'Copia l’esempio' }));
    expect(await navigator.clipboard.readText()).toContain('Authorization: Bearer <chiave>');
  });

  it('lists and revokes without api_keys.use, but does not create', async () => {
    install(['sessions.use'], { keys: [makeKey()] });
    const { user } = renderApp('/profilo/chiavi');
    await table();
    expect(screen.queryByRole('button', { name: 'Nuova chiave' })).not.toBeInTheDocument();
    expect(screen.getByText(/Il tuo ruolo non permette di usare le chiavi API/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Azioni per la chiave Script notturno' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoca' }));
    await user.click(within(await dialog()).getByRole('button', { name: 'Revoca la chiave' }));
    await waitFor(() =>
      expect(world.calls).toEqual([{ method: 'DELETE', path: '/api-keys/k1', body: null }]),
    );
  });

  it('warns that changing the password revokes the keys', async () => {
    install(MEMBER);
    renderApp('/profilo/chiavi');
    expect(await screen.findByText(/revoca per sempre tutte le tue chiavi/)).toBeVisible();
  });

  it('is in the user menu and the palette with the permission', async () => {
    install(MEMBER);
    const { user, router } = renderApp('/sessioni');
    await user.click(await screen.findByRole('button', { name: 'Menu utente' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Chiavi API' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/profilo/chiavi'));
    await user.keyboard('{Control>}k{/Control}');
    await user.type(await screen.findByRole('combobox'), 'chiavi');
    expect(await screen.findByRole('option', { name: /Chiavi API/ })).toBeInTheDocument();
  });

  it('disables creation at the active key limit', async () => {
    install(MEMBER, { max_keys: 1, keys: [makeKey()] });
    renderApp('/profilo/chiavi');
    await table();
    expect(screen.getByRole('button', { name: 'Nuova chiave' })).toBeDisabled();
  });
});

describe('create', () => {
  it('sends no scopes for "all" and the chosen ones otherwise', async () => {
    install(MEMBER);
    const { user } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    let d = await dialog();
    await user.type(within(d).getByLabelText('Nome'), 'Tutti');
    await user.type(within(d).getByLabelText('Password attuale'), PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    await within(await dialog()).findByText('La tua chiave');
    expect(world.calls[0]!.body).toEqual({
      name: 'Tutti',
      expires_in_days: 30,
      current_password: PASSWORD,
    });
    await user.click(screen.getByRole('button', { name: 'Ho copiato la chiave' }));

    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    d = await dialog();
    await user.type(within(d).getByLabelText('Nome'), 'Scelti');
    await user.type(within(d).getByLabelText('Password attuale'), PASSWORD);
    await user.click(within(d).getByRole('radio', { name: 'Scegli' }));
    await user.click(within(d).getByRole('checkbox', { name: 'sessions.use' }));
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    await within(await dialog()).findByText('La tua chiave');
    expect(world.calls[1]!.body).toEqual({
      name: 'Scelti',
      expires_in_days: 30,
      scopes: ['sessions.use'],
      current_password: PASSWORD,
    });
  });

  it('offers only the permissions a key may carry', async () => {
    install(ADMIN);
    const { user } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    const d = await dialog();
    await user.click(within(d).getByRole('radio', { name: 'Scegli' }));
    const boxes = within(d)
      .getAllByRole('checkbox')
      .map((c) => c.closest('label')!.textContent);
    for (const banned of [
      'users.manage',
      'roles.manage',
      'providers.manage',
      'settings.manage',
      'collections.manage',
      'audit.read',
    ]) {
      expect(boxes).not.toContain(banned);
    }
    expect(boxes).toContain('sessions.use');
    expect(boxes).toContain('api_keys.use');
  });

  it('validates name, days and scopes before calling the server', async () => {
    install(MEMBER, { max_days: 30 });
    const { user } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    const d = await dialog();
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    expect(within(d).getByText('Scrivi un nome.')).toBeInTheDocument();
    await user.type(within(d).getByLabelText('Nome'), 'x'.repeat(81));
    await user.clear(within(d).getByLabelText('Scade tra (giorni)'));
    await user.type(within(d).getByLabelText('Scade tra (giorni)'), '31');
    await user.click(within(d).getByRole('radio', { name: 'Scegli' }));
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    expect(within(d).getByText('Il nome può avere al massimo 80 caratteri.')).toBeInTheDocument();
    expect(within(d).getByText('Scrivi un numero di giorni da 1 a 30.')).toBeInTheDocument();
    expect(within(d).getByText('Scegli almeno un permesso.')).toBeInTheDocument();
    expect(world.calls).toHaveLength(0);
  });

  it('asks for the TOTP code when required and maps the server errors', async () => {
    install(MEMBER, { mfa_required: true });
    const { user } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    const d = await dialog();
    await user.type(within(d).getByLabelText('Nome'), 'Con codice');
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    expect(within(d).getByText('Scrivi il codice di verifica.')).toBeInTheDocument();

    const cases: [number, string, string][] = [
      [403, 'mfa_code_required', 'Serve il codice di verifica a sei cifre.'],
      [403, 'invalid_mfa_code', 'Il codice di verifica non è valido.'],
      [409, 'too_many_keys', 'Hai già il numero massimo di chiavi attive. Revocane una prima.'],
      [
        422,
        'invalid_expiry',
        'La scadenza non è valida: controlla il numero di giorni consentito.',
      ],
      [422, 'invalid_scope', 'Uno degli ambiti scelti non è consentito per una chiave.'],
      [403, 'permission_denied', 'Non hai il permesso di gestire le chiavi API.'],
      [429, 'too_many_requests', 'Troppi tentativi falliti: aspetta un minuto e riprova.'],
      [
        403,
        'not_allowed_with_api_key',
        'Questa azione non si può fare con una chiave API: accedi a MAGI.',
      ],
    ];
    for (const [status, code, text] of cases) {
      world.createError = { status, code };
      await user.type(within(d).getByLabelText('Codice di verifica'), '123456');
      await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
      expect(await within(d).findByText(text)).toBeInTheDocument();
    }
    expect(world.calls.at(-1)!.body).toMatchObject({ mfa_code: '123456' });
  });

  it('asks for the current password, clears it and maps a wrong one', async () => {
    install(MEMBER);
    world.createError = { status: 403, code: 'invalid_password' };
    const { user, client } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    const d = await dialog();
    const field = within(d).getByLabelText('Password attuale');
    expect(field).toHaveAttribute('type', 'password');
    expect(field).toHaveAttribute('autocomplete', 'current-password');
    expect(within(d).queryByLabelText('Codice di verifica')).not.toBeInTheDocument();
    await user.type(within(d).getByLabelText('Nome'), 'Password');
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    expect(within(d).getByText('Scrivi la tua password attuale.')).toBeInTheDocument();
    expect(world.calls).toHaveLength(0);
    await user.type(field, PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    expect(
      await within(d).findByText('La password attuale manca o non è corretta.'),
    ).toBeInTheDocument();
    expect(field).toHaveValue('');
    const cached = JSON.stringify([
      client
        .getQueryCache()
        .getAll()
        .map((q) => q.state.data),
      client
        .getMutationCache()
        .getAll()
        .map((m) => m.state.variables),
    ]);
    expect(cached).not.toContain(PASSWORD);
  });

  it('reveals the key once, copies it and keeps it out of the caches', async () => {
    install(MEMBER);
    const { user, client } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    let d = await dialog();
    await user.type(within(d).getByLabelText('Nome'), 'Mia');
    await user.type(within(d).getByLabelText('Password attuale'), PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    d = await dialog();
    expect(await within(d).findByTestId('api-key-secret')).toHaveTextContent(SECRET);
    expect(within(d).getByText(/non verrà mostrata di nuovo/)).toBeInTheDocument();
    await user.click(within(d).getByRole('button', { name: 'Copia' }));
    expect(await within(d).findByText('Chiave copiata negli appunti.')).toBeInTheDocument();
    expect(await navigator.clipboard.readText()).toBe(SECRET);

    const inCaches = () =>
      JSON.stringify([
        client
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
        client
          .getMutationCache()
          .getAll()
          .map((m) => m.state.data),
      ]).includes(SECRET);
    expect(inCaches()).toBe(false);

    await user.click(within(d).getByRole('button', { name: 'Ho copiato la chiave' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.body.textContent).not.toContain(SECRET);
    expect(inCaches()).toBe(false);
    // The new key appears in the refreshed list.
    expect(await screen.findByText('magi_AbCd1234…')).toBeInTheDocument();
  });

  it('asks before closing a revealed key with Esc', async () => {
    install(MEMBER);
    const { user } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    let d = await dialog();
    await user.type(within(d).getByLabelText('Nome'), 'Mia');
    await user.type(within(d).getByLabelText('Password attuale'), PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Crea la chiave' }));
    d = await dialog();
    await within(d).findByTestId('api-key-secret');
    await user.keyboard('{Escape}');
    expect(await screen.findByText('Chiudere senza copiare?')).toBeInTheDocument();
    expect(screen.queryByTestId('api-key-secret')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Torna alla chiave' }));
    expect(await screen.findByTestId('api-key-secret')).toHaveTextContent(SECRET);
    await user.keyboard('{Escape}');
    await user.click(await screen.findByRole('button', { name: 'Chiudi comunque' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.body.textContent).not.toContain(SECRET);
  });
});

describe('revoke and menus', () => {
  it('revokes an own key after confirming, from the row menu', async () => {
    install(MEMBER, { keys: [makeKey()] });
    const { user } = renderApp('/profilo/chiavi');
    await table();
    await user.click(screen.getByRole('button', { name: 'Azioni per la chiave Script notturno' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoca' }));
    const d = await dialog();
    expect(within(d).getByText('Revocare la chiave «Script notturno»?')).toBeInTheDocument();
    await user.click(within(d).getByRole('button', { name: 'Revoca la chiave' }));
    await waitFor(() =>
      expect(world.calls).toEqual([{ method: 'DELETE', path: '/api-keys/k1', body: null }]),
    );
    expect(await screen.findByText('Revocata')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Azioni per la chiave Script notturno' }),
    ).not.toBeInTheDocument();
  });

  it('opens the context menu with right-click and Shift+F10, same actions as the buttons', async () => {
    install(MEMBER, {
      keys: [makeKey(), makeKey({ id: 'r', name: 'Tolta', revoked_at: iso(-1) })],
    });
    const { user } = renderApp('/profilo/chiavi');
    const t = await table();
    const row = within(t).getByRole('row', { name: /Script notturno/ });
    fireEvent.contextMenu(row);
    let menu = await screen.findByRole('menu', { name: 'Azioni sulla chiave' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Copia il prefisso', 'Revoca']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Copia il prefisso' }));
    expect(await navigator.clipboard.readText()).toBe('magi_AbCd1234');

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    menu = await screen.findByRole('menu', { name: 'Azioni sulla chiave' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Revoca' }));
    expect(await dialog()).toHaveTextContent('Revocare la chiave');
    await user.click(screen.getByRole('button', { name: 'Annulla' }));

    // A revoked key has no menu.
    fireEvent.contextMenu(within(t).getByRole('row', { name: /Tolta/ }));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
});

describe('team', () => {
  const openCarla = async () => {
    const view = renderApp('/team');
    await view.user.click(await screen.findByText('Carla Neri'));
    return view;
  };

  it('lists the keys of a user and revokes one naming the user', async () => {
    install(ADMIN, {
      userKeys: [
        makeKey({ id: 'u1', name: 'Chiave di Carla' }),
        makeKey({ id: 'u2', name: 'Vecchia', revoked_at: iso(-1) }),
      ],
    });
    const { user } = await openCarla();
    const t = await screen.findByRole('table', { name: 'Chiavi API di Carla Neri' });
    expect(within(t).getByText('Chiave di Carla')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Nuova chiave' })).not.toBeInTheDocument();
    await user.click(
      within(t).getByRole('button', { name: 'Azioni per la chiave Chiave di Carla' }),
    );
    await user.click(await screen.findByRole('menuitem', { name: 'Revoca' }));
    const d = await dialog();
    expect(
      within(d).getByText('Revocare la chiave «Chiave di Carla» di Carla Neri?'),
    ).toBeInTheDocument();
    await user.click(within(d).getByRole('button', { name: 'Revoca la chiave' }));
    await waitFor(() =>
      expect(world.calls).toEqual([
        { method: 'DELETE', path: `/users/${CARLA_ID}/api-keys/u1`, body: null },
      ]),
    );
  });

  it('explains why a key of a more privileged user cannot be revoked', async () => {
    install(ADMIN, { userKeys: [makeKey({ id: 'u1', name: 'Chiave di Carla' })] });
    server.use(
      http.delete(`/api/v1/users/${CARLA_ID}/api-keys/:kid`, () =>
        HttpResponse.json(errorBody('insufficient_privilege'), { status: 403 }),
      ),
    );
    const { user } = await openCarla();
    await screen.findByRole('table', { name: 'Chiavi API di Carla Neri' });
    await user.click(screen.getByRole('button', { name: 'Azioni per la chiave Chiave di Carla' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoca' }));
    const d = await dialog();
    await user.click(within(d).getByRole('button', { name: 'Revoca la chiave' }));
    expect(
      await within(d).findByText(
        'Non puoi revocare la chiave di un utente che ha permessi che tu non hai.',
      ),
    ).toBeInTheDocument();
  });

  it('shows an empty line for a user without keys and supports the context menu', async () => {
    install(ADMIN, { userKeys: [] });
    await openCarla();
    expect(await screen.findByText('Questo utente non ha chiavi API.')).toBeInTheDocument();
  });

  it('opens the context menu on a user key', async () => {
    install(ADMIN, { userKeys: [makeKey({ id: 'u1', name: 'Chiave di Carla' })] });
    await openCarla();
    const t = await screen.findByRole('table', { name: 'Chiavi API di Carla Neri' });
    fireEvent.contextMenu(within(t).getByRole('row', { name: /Chiave di Carla/ }));
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla chiave' });
    expect(within(menu).getByRole('menuitem', { name: 'Revoca' })).toBeInTheDocument();
  });
});

describe('notification', () => {
  const item = (params: NotificationItem['params']): NotificationItem => ({
    id: 'n',
    kind: 'api_key.expiring',
    created_at: new Date().toISOString(),
    read_at: null,
    params,
    link: { type: 'api_keys', id: 'k1' },
  });

  it('writes the sentence and links to the page', () => {
    expect(notificationText(item({ key_name: 'Script notturno' }))).toBe(
      'La chiave «Script notturno» scade tra pochi giorni.',
    );
    expect(notificationPath(item({}).link)).toBe('/profilo/chiavi');
  });
});

describe('API keys: forbidden scopes', () => {
  it('leaves out whatever the server says no key can carry', async () => {
    install(ADMIN, { forbidden: ['sessions.use'] });
    const { user } = renderApp('/profilo/chiavi');
    await user.click(await screen.findByRole('button', { name: 'Nuova chiave' }));
    const d = await dialog();
    await user.click(within(d).getByRole('radio', { name: 'Scegli' }));
    const boxes = within(d)
      .getAllByRole('checkbox')
      .map((c) => c.closest('label')!.textContent);
    expect(boxes).not.toContain('sessions.use');
    expect(boxes).toContain('users.manage');
  });
});
