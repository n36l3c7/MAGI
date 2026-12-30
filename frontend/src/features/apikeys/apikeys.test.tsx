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

const table = () => screen.findByRole('table', { name: 'Your API keys' });
const dialog = () => screen.findByRole('dialog');

beforeEach(() => {
  vi.restoreAllMocks();
});

describe('page and list', () => {
  it('lists every state with written labels', async () => {
    install(MEMBER, {
      keys: [
        makeKey({ id: 'a', name: 'Chiave A', last_used_at: iso(-1), last_used_ip: '10.0.0.5' }),
        makeKey({ id: 'b', name: 'Due soon', expires_at: iso(3) }),
        makeKey({ id: 'c', name: 'Vecchia', expires_at: iso(-2) }),
        makeKey({ id: 'd', name: 'Tolta', revoked_at: iso(-1) }),
        makeKey({ id: 'e', name: 'Con ambiti', scopes: ['sessions.use', 'documents.read_shared'] }),
        makeKey({ id: 'f', name: 'Senza nulla', scopes: [] }),
      ],
    });
    renderApp('/profile/keys');
    const t = await table();
    const row = (name: string) => within(t).getByRole('row', { name: new RegExp(name) });
    expect(
      within(row('Chiave A')).getByText('Active', { selector: 'span:not([class*=stacked])' }),
    ).toBeInTheDocument();
    expect(within(row('Chiave A')).getByText(/from 10\.0\.0\.5/)).toBeInTheDocument();
    expect(within(row('Chiave A')).getByText('magi_AbCd1234…')).toBeInTheDocument();
    expect(within(row('Chiave A')).getByText('expires in 40 days')).toBeInTheDocument();
    expect(within(row('Senza nulla')).getByText('no permissions')).toBeInTheDocument();
    expect(within(row('Due soon')).getByText('expires in 3 days')).toBeInTheDocument();
    expect(within(row('Due soon')).getByText('never used')).toBeInTheDocument();
    expect(within(row('Vecchia')).getByText('expired', { selector: 'span' })).toBeInTheDocument();
    expect(within(row('Vecchia')).getByText('Expired')).toBeInTheDocument();
    expect(within(row('Tolta')).getByText('Revoked')).toBeInTheDocument();
    expect(within(row('Con ambiti')).getByText('2 permissions')).toBeInTheDocument();
    // Revoked: no actions.
    expect(within(row('Tolta')).queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByText(/4 of 10 keys active/)).toBeInTheDocument();
  });

  it('shows an empty state and the usage example', async () => {
    install(MEMBER);
    renderApp('/profile/keys');
    expect(await screen.findByRole('heading', { name: 'No keys' })).toBeInTheDocument();
    expect(screen.getByTestId('api-key-example')).toHaveTextContent(
      `curl -H "Authorization: Bearer <chiave>" ${window.location.origin}/api/v1/sessions`,
    );
    expect(
      screen.getByText(/cannot manage users, roles, providers, settings, collections.*other keys/),
    ).toBeInTheDocument();
  });

  it('copies the example', async () => {
    install(MEMBER);
    const { user } = renderApp('/profile/keys');
    await screen.findByRole('heading', { name: 'No keys' });
    await user.click(screen.getByRole('button', { name: 'Copy example' }));
    expect(await navigator.clipboard.readText()).toContain('Authorization: Bearer <chiave>');
  });

  it('lists and revokes without api_keys.use, but does not create', async () => {
    install(['sessions.use'], { keys: [makeKey()] });
    const { user } = renderApp('/profile/keys');
    await table();
    expect(screen.queryByRole('button', { name: 'New key' })).not.toBeInTheDocument();
    expect(screen.getByText(/Your role does not allow using API keys/)).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Actions for key Script notturno' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoke' }));
    await user.click(within(await dialog()).getByRole('button', { name: 'Revoke key' }));
    await waitFor(() =>
      expect(world.calls).toEqual([{ method: 'DELETE', path: '/api-keys/k1', body: null }]),
    );
  });

  it('warns that changing the password revokes the keys', async () => {
    install(MEMBER);
    renderApp('/profile/keys');
    expect(await screen.findByText(/revokes all your keys for good/)).toBeVisible();
  });

  it('is in the user menu and the palette with the permission', async () => {
    install(MEMBER);
    const { user, router } = renderApp('/sessions');
    await user.click(await screen.findByRole('button', { name: 'User menu' }));
    await user.click(await screen.findByRole('menuitem', { name: 'API keys' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/profile/keys'));
    await user.keyboard('{Control>}k{/Control}');
    await user.type(await screen.findByRole('combobox'), 'chiavi');
    expect(await screen.findByRole('option', { name: /API keys/ })).toBeInTheDocument();
  });

  it('disables creation at the active key limit', async () => {
    install(MEMBER, { max_keys: 1, keys: [makeKey()] });
    renderApp('/profile/keys');
    await table();
    expect(screen.getByRole('button', { name: 'New key' })).toBeDisabled();
  });
});

describe('create', () => {
  it('sends no scopes for "all" and the chosen ones otherwise', async () => {
    install(MEMBER);
    const { user } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    let d = await dialog();
    await user.type(within(d).getByLabelText('Name'), 'All');
    await user.type(within(d).getByLabelText('Current password'), PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    await within(await dialog()).findByText('Your key');
    expect(world.calls[0]!.body).toEqual({
      name: 'All',
      expires_in_days: 30,
      current_password: PASSWORD,
    });
    await user.click(screen.getByRole('button', { name: 'I have copied the key' }));

    await user.click(await screen.findByRole('button', { name: 'New key' }));
    d = await dialog();
    await user.type(within(d).getByLabelText('Name'), 'Scelti');
    await user.type(within(d).getByLabelText('Current password'), PASSWORD);
    await user.click(within(d).getByRole('radio', { name: 'Choose' }));
    await user.click(within(d).getByRole('checkbox', { name: 'sessions.use' }));
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    await within(await dialog()).findByText('Your key');
    expect(world.calls[1]!.body).toEqual({
      name: 'Scelti',
      expires_in_days: 30,
      scopes: ['sessions.use'],
      current_password: PASSWORD,
    });
  });

  it('offers only the permissions a key may carry', async () => {
    install(ADMIN);
    const { user } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    const d = await dialog();
    await user.click(within(d).getByRole('radio', { name: 'Choose' }));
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
    const { user } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    const d = await dialog();
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    expect(within(d).getByText('Enter a name.')).toBeInTheDocument();
    await user.type(within(d).getByLabelText('Name'), 'x'.repeat(81));
    await user.clear(within(d).getByLabelText('Expires in (days)'));
    await user.type(within(d).getByLabelText('Expires in (days)'), '31');
    await user.click(within(d).getByRole('radio', { name: 'Choose' }));
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    expect(within(d).getByText('The name can be at most 80 characters.')).toBeInTheDocument();
    expect(within(d).getByText('Enter a number of days from 1 to 30.')).toBeInTheDocument();
    expect(within(d).getByText('Choose at least one permission.')).toBeInTheDocument();
    expect(world.calls).toHaveLength(0);
  });

  it('asks for the TOTP code when required and maps the server errors', async () => {
    install(MEMBER, { mfa_required: true });
    const { user } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    const d = await dialog();
    await user.type(within(d).getByLabelText('Name'), 'Con codice');
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    expect(within(d).getByText('Enter the verification code.')).toBeInTheDocument();

    const cases: [number, string, string][] = [
      [403, 'mfa_code_required', 'The six-digit verification code is required.'],
      [403, 'invalid_mfa_code', 'The verification code is not valid.'],
      [
        409,
        'too_many_keys',
        'You already have the maximum number of active keys. Revoke one first.',
      ],
      [422, 'invalid_expiry', 'The expiry is not valid: check the allowed number of days.'],
      [422, 'invalid_scope', 'One of the chosen scopes is not allowed for a key.'],
      [403, 'permission_denied', 'You do not have permission to manage API keys.'],
      [429, 'too_many_requests', 'Too many failed attempts: wait a minute and try again.'],
      [
        403,
        'not_allowed_with_api_key',
        'This action cannot be done with an API key: sign in to MAGI.',
      ],
    ];
    for (const [status, code, text] of cases) {
      world.createError = { status, code };
      await user.type(within(d).getByLabelText('Verification code'), '123456');
      await user.click(within(d).getByRole('button', { name: 'Create key' }));
      expect(await within(d).findByText(text)).toBeInTheDocument();
    }
    expect(world.calls.at(-1)!.body).toMatchObject({ mfa_code: '123456' });
  });

  it('asks for the current password, clears it and maps a wrong one', async () => {
    install(MEMBER);
    world.createError = { status: 403, code: 'invalid_password' };
    const { user, client } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    const d = await dialog();
    const field = within(d).getByLabelText('Current password');
    expect(field).toHaveAttribute('type', 'password');
    expect(field).toHaveAttribute('autocomplete', 'current-password');
    expect(within(d).queryByLabelText('Verification code')).not.toBeInTheDocument();
    await user.type(within(d).getByLabelText('Name'), 'Password');
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    expect(within(d).getByText('Enter your current password.')).toBeInTheDocument();
    expect(world.calls).toHaveLength(0);
    await user.type(field, PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    expect(
      await within(d).findByText('The current password is missing or wrong.'),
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
    const { user, client } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    let d = await dialog();
    await user.type(within(d).getByLabelText('Name'), 'Mia');
    await user.type(within(d).getByLabelText('Current password'), PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    d = await dialog();
    expect(await within(d).findByTestId('api-key-secret')).toHaveTextContent(SECRET);
    expect(within(d).getByText(/will not be shown again/)).toBeInTheDocument();
    await user.click(within(d).getByRole('button', { name: 'Copy' }));
    expect(await within(d).findByText('Key copied to the clipboard.')).toBeInTheDocument();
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

    await user.click(within(d).getByRole('button', { name: 'I have copied the key' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.body.textContent).not.toContain(SECRET);
    expect(inCaches()).toBe(false);
    // The new key appears in the refreshed list.
    expect(await screen.findByText('magi_AbCd1234…')).toBeInTheDocument();
  });

  it('asks before closing a revealed key with Esc', async () => {
    install(MEMBER);
    const { user } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    let d = await dialog();
    await user.type(within(d).getByLabelText('Name'), 'Mia');
    await user.type(within(d).getByLabelText('Current password'), PASSWORD);
    await user.click(within(d).getByRole('button', { name: 'Create key' }));
    d = await dialog();
    await within(d).findByTestId('api-key-secret');
    await user.keyboard('{Escape}');
    expect(await screen.findByText('Close without copying?')).toBeInTheDocument();
    expect(screen.queryByTestId('api-key-secret')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Back to the key' }));
    expect(await screen.findByTestId('api-key-secret')).toHaveTextContent(SECRET);
    await user.keyboard('{Escape}');
    await user.click(await screen.findByRole('button', { name: 'Close anyway' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(document.body.textContent).not.toContain(SECRET);
  });
});

describe('revoke and menus', () => {
  it('revokes an own key after confirming, from the row menu', async () => {
    install(MEMBER, { keys: [makeKey()] });
    const { user } = renderApp('/profile/keys');
    await table();
    await user.click(screen.getByRole('button', { name: 'Actions for key Script notturno' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoke' }));
    const d = await dialog();
    expect(within(d).getByText('Revoke the key “Script notturno”?')).toBeInTheDocument();
    await user.click(within(d).getByRole('button', { name: 'Revoke key' }));
    await waitFor(() =>
      expect(world.calls).toEqual([{ method: 'DELETE', path: '/api-keys/k1', body: null }]),
    );
    expect(await screen.findByText('Revoked')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Actions for key Script notturno' }),
    ).not.toBeInTheDocument();
  });

  it('opens the context menu with right-click and Shift+F10, same actions as the buttons', async () => {
    install(MEMBER, {
      keys: [makeKey(), makeKey({ id: 'r', name: 'Tolta', revoked_at: iso(-1) })],
    });
    const { user } = renderApp('/profile/keys');
    const t = await table();
    const row = within(t).getByRole('row', { name: /Script notturno/ });
    fireEvent.contextMenu(row);
    let menu = await screen.findByRole('menu', { name: 'Key actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Copy prefix', 'Revoke']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Copy prefix' }));
    expect(await navigator.clipboard.readText()).toBe('magi_AbCd1234');

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    menu = await screen.findByRole('menu', { name: 'Key actions' });
    await user.click(within(menu).getByRole('menuitem', { name: 'Revoke' }));
    expect(await dialog()).toHaveTextContent('Revoke the key');
    await user.click(screen.getByRole('button', { name: 'Cancel' }));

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
    const t = await screen.findByRole('table', { name: 'API keys of Carla Neri' });
    expect(within(t).getByText('Chiave di Carla')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New key' })).not.toBeInTheDocument();
    await user.click(within(t).getByRole('button', { name: 'Actions for key Chiave di Carla' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoke' }));
    const d = await dialog();
    expect(
      within(d).getByText('Revoke the key “Chiave di Carla” of Carla Neri?'),
    ).toBeInTheDocument();
    await user.click(within(d).getByRole('button', { name: 'Revoke key' }));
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
    await screen.findByRole('table', { name: 'API keys of Carla Neri' });
    await user.click(screen.getByRole('button', { name: 'Actions for key Chiave di Carla' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Revoke' }));
    const d = await dialog();
    await user.click(within(d).getByRole('button', { name: 'Revoke key' }));
    expect(
      await within(d).findByText(
        'You cannot revoke the key of a user who has permissions you do not have.',
      ),
    ).toBeInTheDocument();
  });

  it('shows an empty line for a user without keys and supports the context menu', async () => {
    install(ADMIN, { userKeys: [] });
    await openCarla();
    expect(await screen.findByText('This user has no API keys.')).toBeInTheDocument();
  });

  it('opens the context menu on a user key', async () => {
    install(ADMIN, { userKeys: [makeKey({ id: 'u1', name: 'Chiave di Carla' })] });
    await openCarla();
    const t = await screen.findByRole('table', { name: 'API keys of Carla Neri' });
    fireEvent.contextMenu(within(t).getByRole('row', { name: /Chiave di Carla/ }));
    const menu = await screen.findByRole('menu', { name: 'Key actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Revoke' })).toBeInTheDocument();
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
      'The key “Script notturno” expires in a few days.',
    );
    expect(notificationPath(item({}).link)).toBe('/profile/keys');
  });
});

describe('API keys: forbidden scopes', () => {
  it('leaves out whatever the server says no key can carry', async () => {
    install(ADMIN, { forbidden: ['sessions.use'] });
    const { user } = renderApp('/profile/keys');
    await user.click(await screen.findByRole('button', { name: 'New key' }));
    const d = await dialog();
    await user.click(within(d).getByRole('radio', { name: 'Choose' }));
    const boxes = within(d)
      .getAllByRole('checkbox')
      .map((c) => c.closest('label')!.textContent);
    expect(boxes).not.toContain('sessions.use');
    expect(boxes).toContain('users.manage');
  });
});
