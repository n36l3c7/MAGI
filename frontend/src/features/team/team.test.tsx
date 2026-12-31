import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it } from 'vitest';
import type { AuditEvent, DeletionPreview, Role, User } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, makeRole, makeUser, page } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { chooseOption, openSelect } from '../../test/select';
import { PermissionMatrix } from './PermissionMatrix';

const ME_ID = '11111111-1111-4111-8111-111111111111';
const EDITOR_ID = '22222222-2222-4222-8222-222222222222';
const BRUNO_ID = '33333333-3333-4333-8333-333333333333';
const ADMIN_ID = '44444444-4444-4444-8444-444444444444';
const CARLA_ID = '55555555-5555-4555-8555-555555555555';
const CUSTOM_ID = '66666666-6666-4666-8666-666666666666';

interface Call {
  method: string;
  path: string;
  body: unknown;
  query: Record<string, string>;
}

interface World {
  users: User[];
  roles: Role[];
  audit: AuditEvent[];
  mfaAll: boolean;
  calls: Call[];
  fail: Record<string, { status: number; code: string }>;
  brief: boolean;
}

const world: World = {
  users: [],
  roles: [],
  audit: [],
  mfaAll: false,
  calls: [],
  fail: {},
  brief: false,
};

function event(n: number, overrides: Partial<AuditEvent> = {}): AuditEvent {
  return {
    id: `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`,
    at: '2026-12-20T09:00:00Z',
    actor_id: ME_ID,
    actor_username: 'alice',
    action: 'user.created',
    target_type: 'user',
    target_id: `target-${n}`,
    api_key_public_id: null,
    details: { username: 'bruno' },
    ...overrides,
  };
}

const INPUT = { selector: 'input' };

function install(permissions: string[], overrides: Partial<World> = {}) {
  world.users = [
    makeUser({ id: ME_ID, username: 'alice', display_name: 'Alice Rossi', mfa_enabled: true }),
    makeUser({ must_change_password: true }),
    makeUser({
      id: CARLA_ID,
      username: 'carla',
      display_name: 'Carla Neri',
      is_active: false,
      role_id: ADMIN_ID,
      last_login_at: '2026-12-01T10:00:00Z',
    }),
  ];
  world.roles = [
    makeRole({ user_count: 2, permissions: ['sessions.use', 'documents.read_shared'] }),
    makeRole({ id: ADMIN_ID, name: 'admin', user_count: 1, permissions: [...ALL_PERMISSIONS] }),
    makeRole({
      id: CUSTOM_ID,
      name: 'custom',
      is_system: false,
      description: 'Ruolo di prova',
      user_count: 0,
      mfa_required: true,
      permissions: ['sessions.use'],
    }),
  ];
  world.audit = [event(1)];
  world.mfaAll = false;
  world.calls = [];
  world.fail = {};
  world.brief = !permissions.includes('roles.manage');
  Object.assign(world, overrides);

  mockAuthServer(makeMe({ permissions }));

  const record = async (request: Request, path: string) => {
    let body: unknown = null;
    if (request.method !== 'GET' && request.method !== 'DELETE') {
      try {
        body = await request.json();
      } catch {
        body = null;
      }
    }
    const query = Object.fromEntries(new URL(request.url).searchParams);
    world.calls.push({ method: request.method, path, body, query });
    return { body: body as Record<string, unknown> | null, query };
  };
  const failure = (key: string) => {
    const f = world.fail[key];
    return f ? HttpResponse.json(errorBody(f.code), { status: f.status }) : null;
  };

  server.use(
    http.get('/api/v1/users', async ({ request }) => {
      const { query } = await record(request, '/users');
      const offset = Number(query['offset'] ?? 0);
      return HttpResponse.json(
        page(world.users.slice(offset), { offset, limit: 25, total: world.users.length }),
      );
    }),
    http.post('/api/v1/users', async ({ request }) => {
      const { body } = await record(request, '/users');
      const failed = failure('POST /users');
      if (failed) return failed;
      const user = makeUser({
        id: '77777777-7777-4777-8777-777777777777',
        username: String(body?.['username']),
        display_name: String(body?.['display_name']),
        role_id: String(body?.['role_id']),
        must_change_password: true,
      });
      world.users.push(user);
      return HttpResponse.json(user, { status: 201 });
    }),
    http.patch('/api/v1/users/:id', async ({ request, params }) => {
      const { body } = await record(request, `/users/${String(params['id'])}`);
      const failed = failure('PATCH /users');
      if (failed) return failed;
      const user = world.users.find((u) => u.id === params['id'])!;
      Object.assign(user, body);
      return HttpResponse.json(user);
    }),
    http.post('/api/v1/users/:id/reset-password', async ({ request, params }) => {
      await record(request, `/users/${String(params['id'])}/reset-password`);
      const failed = failure('POST reset-password');
      if (failed) return failed;
      return HttpResponse.json(world.users.find((u) => u.id === params['id']));
    }),
    http.post('/api/v1/users/:id/reset-mfa', async ({ request, params }) => {
      await record(request, `/users/${String(params['id'])}/reset-mfa`);
      const failed = failure('POST reset-mfa');
      if (failed) return failed;
      return HttpResponse.json(world.users.find((u) => u.id === params['id']));
    }),
    http.get('/api/v1/roles', async ({ request }) => {
      await record(request, '/roles');
      if (world.brief) {
        // users.manage without roles.manage: id, name, description, is_system only.
        return HttpResponse.json(
          page(
            world.roles.map(({ id, name, description, is_system }) => ({
              id,
              name,
              description,
              is_system,
            })),
            { limit: 200 },
          ),
        );
      }
      return HttpResponse.json(page(world.roles, { limit: 200 }));
    }),
    http.get('/api/v1/permissions', () =>
      HttpResponse.json(
        page(
          [...ALL_PERMISSIONS].sort().map((name) => ({
            name,
            description: `English description of ${name}`,
          })),
          { limit: 100 },
        ),
      ),
    ),
    http.post('/api/v1/roles', async ({ request }) => {
      const { body } = await record(request, '/roles');
      const failed = failure('POST /roles');
      if (failed) return failed;
      const role = makeRole({
        id: '88888888-8888-4888-8888-888888888888',
        is_system: false,
        user_count: 0,
        ...(body as Partial<Role>),
      });
      world.roles.push(role);
      return HttpResponse.json(role, { status: 201 });
    }),
    http.patch('/api/v1/roles/:id', async ({ request, params }) => {
      const { body } = await record(request, `/roles/${String(params['id'])}`);
      const failed = failure('PATCH /roles');
      if (failed) return failed;
      const role = world.roles.find((r) => r.id === params['id'])!;
      Object.assign(role, body);
      return HttpResponse.json(role);
    }),
    http.delete('/api/v1/roles/:id', async ({ request, params }) => {
      await record(request, `/roles/${String(params['id'])}`);
      const failed = failure('DELETE /roles');
      if (failed) return failed;
      world.roles = world.roles.filter((r) => r.id !== params['id']);
      return new HttpResponse(null, { status: 204 });
    }),
    http.get('/api/v1/settings/security', () =>
      HttpResponse.json({ mfa_required_for_all: world.mfaAll }),
    ),
    http.put('/api/v1/settings/security', async ({ request }) => {
      const { body } = await record(request, '/settings/security');
      const failed = failure('PUT security');
      if (failed) return failed;
      world.mfaAll = Boolean(body?.['mfa_required_for_all']);
      return HttpResponse.json({ mfa_required_for_all: world.mfaAll });
    }),
    http.get('/api/v1/audit/actions', () =>
      HttpResponse.json({
        actions: ['provider.updated', 'user.created'],
        target_types: ['provider', 'user'],
      }),
    ),
    http.get('/api/v1/audit', async ({ request }) => {
      const { query } = await record(request, '/audit');
      const offset = Number(query['offset'] ?? 0);
      return HttpResponse.json(
        page(world.audit.slice(offset, offset + 25), {
          offset,
          limit: 25,
          total: world.audit.length,
        }),
      );
    }),
  );
}

const callsTo = (method: string, path: string) =>
  world.calls.filter((c) => c.method === method && c.path === path);

type User_ = ReturnType<typeof renderApp>['user'];

async function openMenu(user: User_, name: string, item: string) {
  await user.click(await screen.findByRole('button', { name }));
  await user.click(screen.getByRole('menuitem', { name: item }));
}

describe('Team: tabs by permission', () => {
  it.each([
    [['users.manage'], ['Members', 'Deleted users']],
    [['roles.manage'], ['Roles']],
    [['settings.manage'], ['Security']],
    [['audit.read'], ['Audit log']],
    [
      ['users.manage', 'roles.manage', 'settings.manage', 'audit.read'],
      ['Members', 'Deleted users', 'Roles', 'Security', 'Audit log'],
    ],
    [
      ['users.manage', 'audit.read'],
      ['Members', 'Deleted users', 'Audit log'],
    ],
  ])('with %j shows the tabs %j', async (permissions, tabs) => {
    install(permissions);
    renderApp('/team');
    const list = await screen.findByRole('tablist', { name: 'Team sections' });
    expect(
      within(list)
        .getAllByRole('tab')
        .map((tab) => tab.textContent),
    ).toEqual(tabs);
  });

  it('refuses the page to a role with none of the permissions', async () => {
    install(['sessions.use']);
    renderApp('/team');
    expect(
      await screen.findByRole('heading', { name: 'Access not allowed', level: 1 }),
    ).toBeInTheDocument();
  });
});

describe('Team: Membri', () => {
  beforeEach(() => install(ALL_PERMISSIONS));

  it('lists members with role, state, MFA and last login', async () => {
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Member list' });
    await waitFor(() => expect(within(table).getAllByRole('row')[2]).toHaveTextContent('editor'));
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(4);
    expect(rows[1]).toHaveTextContent('Alice Rossi (you)');
    expect(rows[1]).toHaveTextContent('Active');
    expect(rows[2]).toHaveTextContent('Bruno Verdi');
    expect(rows[2]).toHaveTextContent('Must change password');
    expect(rows[2]).toHaveTextContent('Off');
    expect(rows[2]).toHaveTextContent('Never');
    expect(rows[3]).toHaveTextContent('Deactivated');
    expect(rows[3]).toHaveTextContent('admin');
  });

  it('creates a member and shows the temporary password once, until it is handed over', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'New member' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Username'), 'dario');
    await user.type(form.getByLabelText('Display name'), 'Dario Gialli');
    await chooseOption(user, form.getByLabelText('Role'), 'editor');
    await user.click(form.getByRole('button', { name: 'Create member' }));

    const dialog = within(
      await screen.findByRole('dialog', { name: /Temporary password of Dario Gialli/ }),
    );
    const sent = callsTo('POST', '/users')[0]!.body as Record<string, string>;
    expect(sent['password']).toHaveLength(22);
    expect(sent['username']).toBe('dario');
    expect(sent['role_id']).toBe(EDITOR_ID);
    expect(dialog.getByText(sent['password']!)).toBeInTheDocument();

    // It cannot be dismissed without confirming the handover.
    const done = dialog.getByRole('button', { name: 'Done' });
    expect(done).toBeDisabled();
    await user.click(dialog.getByRole('button', { name: 'Close' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(/Confirm you have given it/);
    expect(screen.getByRole('dialog', { name: /Temporary password/ })).toBeInTheDocument();

    await user.click(dialog.getByRole('checkbox', { name: 'I have given it to the member' }));
    expect(done).toBeEnabled();
    await user.click(done);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    // Gone from the page, and the list now shows the new member.
    expect(document.body.textContent).not.toContain(sent['password']);
    expect(await screen.findByText('Dario Gialli')).toBeInTheDocument();
  });

  it('checks the create form before sending anything', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'New member' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Username'), '-bad name');
    await user.click(form.getByRole('button', { name: 'Create member' }));
    expect(await form.findByText(/The username allows/)).toBeInTheDocument();
    expect(form.getByText('Enter the display name.')).toBeInTheDocument();
    expect(form.getByText('Choose a role.')).toBeInTheDocument();
    expect(callsTo('POST', '/users')).toHaveLength(0);
  });

  it('disables roles whose permissions the actor does not hold, with the reason', async () => {
    install(['users.manage', 'roles.manage', 'sessions.use', 'documents.read_shared']);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'New member' }));
    const select = within(screen.getByRole('dialog')).getByLabelText('Role');
    const options = await openSelect(user, select);
    const admin = options.find((o) =>
      /admin \(permissions you do not have\)/.test(o.textContent ?? ''),
    );
    expect(admin).toHaveAttribute('aria-disabled', 'true');
    expect(options.find((o) => o.textContent === 'editor')).not.toHaveAttribute('aria-disabled');
  });

  it.each([
    ['username_taken', 409, /username is already in use/],
    ['insufficient_privilege', 403, /permissions you do not have/],
  ])('explains the create refusal %s', async (code, status, text) => {
    world.fail['POST /users'] = { status, code };
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'New member' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Username'), 'dario');
    await user.type(form.getByLabelText('Display name'), 'Dario');
    await chooseOption(user, form.getByLabelText('Role'), 'editor');
    await user.click(form.getByRole('button', { name: 'Create member' }));
    expect(await form.findByRole('alert')).toHaveTextContent(text);
    expect(screen.queryByRole('dialog', { name: /Temporary password/ })).toBeNull();
  });

  it('changes a role', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Change role');
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.queryByLabelText(/current password/i, INPUT)).toBeNull();
    await chooseOption(user, dialog.getByLabelText('Role'), 'custom');
    await user.click(dialog.getByRole('button', { name: 'Assign role' }));
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${BRUNO_ID}`)[0]?.body).toEqual({ role_id: CUSTOM_ID }),
    );
  });

  it('asks who you are before making somebody a manager of users', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Change role');
    const dialog = within(screen.getByRole('dialog'));
    await chooseOption(user, dialog.getByLabelText('Role'), 'admin');
    const assign = dialog.getByRole('button', { name: 'Assign role' });
    expect(assign).toBeDisabled();
    await user.type(dialog.getByLabelText(/current password/i, INPUT), 'mine');
    await user.click(assign);
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${BRUNO_ID}`)[0]?.body).toEqual({
        role_id: ADMIN_ID,
        current_password: 'mine',
      }),
    );
  });

  it('asks for it to create one too', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'New member' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Username'), 'dario');
    await user.type(form.getByLabelText('Display name'), 'Dario Gialli');
    await chooseOption(user, form.getByLabelText('Role'), 'admin');
    expect(form.getByRole('button', { name: 'Create member' })).toBeDisabled();
    await user.type(form.getByLabelText(/current password/i, INPUT), 'mine');
    await user.click(form.getByRole('button', { name: 'Create member' }));
    await screen.findByRole('dialog', { name: /Temporary password of Dario Gialli/ });
    expect(callsTo('POST', '/users')[0]!.body).toMatchObject({ current_password: 'mine' });
  });

  it.each([
    ['Reset password', 'reset-password'],
    ['Reset MFA', 'reset-mfa'],
  ])('asks for it over a manager of users: %s', async (action, path) => {
    world.fail[`POST ${path}`] = { status: 403, code: 'invalid_password' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Carla Neri', action);
    const dialog = within(screen.getByRole('dialog'));
    const confirm = dialog.getByRole('button', { name: action });
    expect(confirm).toBeDisabled();
    await user.type(dialog.getByLabelText(/current password/i, INPUT), 'wrong');
    await user.click(confirm);
    expect(await dialog.findByRole('alert')).toHaveTextContent(/password is missing or wrong/);
    expect(dialog.getByLabelText(/current password/i, INPUT)).toHaveValue('');
    delete world.fail[`POST ${path}`];
    await user.type(dialog.getByLabelText(/current password/i, INPUT), 'mine');
    await user.click(confirm);
    await waitFor(() =>
      expect(callsTo('POST', `/users/${CARLA_ID}/${path}`)[1]?.body).toMatchObject({
        current_password: 'mine',
      }),
    );
  });

  it('explains an escalation refusal when changing a role', async () => {
    world.fail['PATCH /users'] = { status: 403, code: 'insufficient_privilege' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Change role');
    const dialog = within(screen.getByRole('dialog'));
    await chooseOption(user, dialog.getByLabelText('Role'), 'custom');
    await user.click(dialog.getByRole('button', { name: 'Assign role' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'You cannot grant or change permissions you do not have',
    );
  });

  it('cannot change or deactivate yourself from the menu', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Actions for Alice Rossi' }));
    expect(screen.getByRole('menuitem', { name: 'Change role' })).toBeDisabled();
    expect(screen.getByRole('menuitem', { name: 'Deactivate' })).toBeDisabled();
    expect(screen.getByRole('menuitem', { name: 'Reset MFA' })).toBeEnabled();
  });

  it('deactivates after a confirmation and explains the last-manager refusal', async () => {
    world.fail['PATCH /users'] = { status: 409, code: 'last_user_manager' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Deactivate');
    const dialog = within(screen.getByRole('dialog', { name: 'Deactivate Bruno Verdi?' }));
    await user.click(dialog.getByRole('button', { name: 'Deactivate' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'At least one active user who can manage members must remain.',
    );
    expect(callsTo('PATCH', `/users/${BRUNO_ID}`)[0]?.body).toEqual({ is_active: false });
  });

  it('explains the last role manager refusal too', async () => {
    world.fail['PATCH /users'] = { status: 409, code: 'last_role_manager' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Deactivate');
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Deactivate' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(/manage roles/);
  });

  it('reactivates a member', async () => {
    world.users[2]!.role_id = EDITOR_ID;
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Carla Neri', 'Reactivate');
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Reactivate' }),
    );
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${CARLA_ID}`)[0]?.body).toEqual({ is_active: true }),
    );
  });

  it('asks who you are before giving back an account that manages users', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Carla Neri', 'Reactivate');
    const dialog = within(screen.getByRole('dialog'));
    const confirm = dialog.getByRole('button', { name: 'Reactivate' });
    expect(confirm).toBeDisabled();
    await user.type(dialog.getByLabelText(/current password/i, INPUT), 'mine');
    await user.click(confirm);
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${CARLA_ID}`)[0]?.body).toEqual({
        is_active: true,
        current_password: 'mine',
      }),
    );
  });

  it('asks for it to change the address of a manager of users, not to clear it', async () => {
    world.users[2]!.email = 'carla@example.org';
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Carla Neri', 'Change e-mail');
    const dialog = within(screen.getByRole('dialog'));
    const field = dialog.getByRole('textbox');
    await user.clear(field);
    expect(dialog.queryByLabelText(/current password/i, INPUT)).toBeNull();
    await user.type(field, 'new@example.org');
    await user.type(dialog.getByLabelText(/current password/i, INPUT), 'mine');
    await user.click(dialog.getByRole('button', { name: 'Save address' }));
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${CARLA_ID}`)[0]?.body).toEqual({
        email: 'new@example.org',
        current_password: 'mine',
      }),
    );
  });

  it('resets a password and shows the new one once', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Reset password');
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset password' }),
    );
    const reveal = within(
      await screen.findByRole('dialog', { name: /New temporary password of Bruno Verdi/ }),
    );
    const sent = callsTo('POST', `/users/${BRUNO_ID}/reset-password`)[0]!.body as {
      password: string;
    };
    expect(reveal.getByText(sent.password)).toBeInTheDocument();
    expect(reveal.getByRole('button', { name: 'Done' })).toBeDisabled();
    await user.click(reveal.getByRole('checkbox'));
    await user.click(reveal.getByRole('button', { name: 'Done' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.body.textContent).not.toContain(sent.password);
  });

  it('resets the MFA after a confirmation', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Alice Rossi', 'Reset MFA');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset MFA' }));
    await waitFor(() => expect(callsTo('POST', `/users/${ME_ID}/reset-mfa`)).toHaveLength(1));
  });
});

describe('Team: Membri without roles.manage', () => {
  it('asks who you are when the server does: here the role does not tell', async () => {
    install(['users.manage']);
    world.fail['POST reset-mfa'] = { status: 403, code: 'mfa_code_required' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Carla Neri', 'Reset MFA');
    const dialog = within(screen.getByRole('dialog'));
    const confirm = dialog.getByRole('button', { name: 'Reset MFA' });
    await user.click(confirm);
    const field = await dialog.findByLabelText(/code/i);
    expect(confirm).toBeDisabled();
    world.fail = {};
    await user.type(field, '123 456');
    await user.click(confirm);
    await waitFor(() =>
      expect(callsTo('POST', `/users/${CARLA_ID}/reset-mfa`)[1]?.body).toEqual({
        mfa_code: '123456',
      }),
    );
  });

  it('uses the brief role list: every role is named and offered', async () => {
    install(['users.manage']);
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Member list' });
    await waitFor(() =>
      expect(within(screen.getByRole('table')).getAllByRole('row')[3]).toHaveTextContent('admin'),
    );
    expect(screen.queryByText(/Without the permission to manage roles/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'New member' }));
    const select = within(screen.getByRole('dialog')).getByLabelText('Role');
    await openSelect(user, select);
    await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(4));
    const options = screen.getAllByRole('option');
    expect(options.find((o) => o.textContent === 'admin')).not.toHaveAttribute('aria-disabled');
    expect(options.find((o) => o.textContent === 'custom')).not.toHaveAttribute('aria-disabled');
    // The backend refuses an escalation; the Ruoli tab is not offered.
    expect(screen.queryByRole('tab', { name: 'Roles' })).toBeNull();
  });
});

describe('Team: Ruoli', () => {
  beforeEach(() =>
    install(['roles.manage', 'sessions.use', 'documents.read_shared', 'audit.read']),
  );

  it('lists roles with members, MFA and permission counts', async () => {
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Role list' });
    const rows = within(table).getAllByRole('row');
    expect(rows[1]).toHaveTextContent('editor');
    expect(rows[1]).toHaveTextContent('System');
    expect(rows[3]).toHaveTextContent('custom');
    expect(rows[3]).toHaveTextContent('Ruolo di prova');
    expect(rows[3]).toHaveTextContent('1 permissions');
  });

  it('shows the matrix by area; permissions the editor lacks are disabled with the reason', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Role list' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'New role' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'New role' }));
    const dialog = within(screen.getByRole('dialog'));
    const matrix = dialog.getByRole('group', { name: 'Permission matrix' });
    expect(within(matrix).getByRole('group', { name: 'Documents' })).toBeInTheDocument();
    expect(within(matrix).getByRole('group', { name: 'Providers' })).toBeInTheDocument();
    const sessions = within(matrix).getByRole('checkbox', {
      name: /Create and use chat sessions/,
    });
    expect(sessions).toBeEnabled();
    const providers = within(matrix).getByRole('checkbox', {
      name: /Manage model providers/,
    });
    expect(providers).toBeDisabled();
    expect(providers).toHaveAccessibleDescription(/You do not have this permission/);
    expect(sessions).toHaveAccessibleDescription('sessions.use');
  });

  it('creates a custom role', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Role list' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'New role' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'New role' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Name'), 'analista');
    await user.click(dialog.getByRole('checkbox', { name: /Create and use chat sessions/ }));
    await user.click(dialog.getByRole('switch', { name: /MFA required/ }));
    await user.click(dialog.getByRole('button', { name: 'Create role' }));
    await waitFor(() =>
      expect(callsTo('POST', '/roles')[0]?.body).toEqual({
        name: 'analista',
        description: '',
        mfa_required: true,
        permissions: ['sessions.use'],
      }),
    );
    expect(await screen.findByText('analista')).toBeInTheDocument();
  });

  it('asks who you are when a role gains the management of users', async () => {
    install(['roles.manage', 'users.manage', 'sessions.use']);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('tab', { name: 'Roles' }));
    await openMenu(user, 'Actions for role “custom”', 'Edit');
    const dialog = within(screen.getByRole('dialog'));
    const manage = dialog.getByRole('checkbox', { description: /^users\.manage/ });
    const save = dialog.getByRole('button', { name: 'Save role' });
    expect(dialog.queryByLabelText(/current password/i, INPUT)).toBeNull();
    await user.click(manage);
    expect(save).toBeDisabled();
    await user.click(manage);
    expect(save).toBeEnabled();
    await user.click(manage);
    await user.type(dialog.getByLabelText(/current password/i, INPUT), 'mine');
    await user.click(save);
    await waitFor(() =>
      expect(callsTo('PATCH', `/roles/${CUSTOM_ID}`)[0]?.body).toMatchObject({
        permissions: ['sessions.use', 'users.manage'],
        current_password: 'mine',
      }),
    );
  });

  it('keeps a system role’s name fixed but lets the rest be edited', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for role “editor”', 'Edit');
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByLabelText('Name')).toBeDisabled();
    await user.click(dialog.getByRole('switch', { name: /MFA required/ }));
    await user.click(dialog.getByRole('button', { name: 'Save role' }));
    await waitFor(() => {
      const body = callsTo('PATCH', `/roles/${EDITOR_ID}`)[0]?.body as Record<string, unknown>;
      expect(body['mfa_required']).toBe(true);
      expect('name' in body).toBe(false);
    });
  });

  it('shows a role with permissions the editor does not hold read only', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for role “admin”', 'Edit');
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(/contains permissions you do not have/i)).toBeInTheDocument();
    expect(dialog.queryByRole('button', { name: 'Save role' })).toBeNull();
    expect(dialog.getByLabelText('Name')).toBeDisabled();
    dialog.getAllByRole('checkbox').forEach((box) => expect(box).toBeDisabled());
  });

  it('explains a name clash', async () => {
    world.fail['POST /roles'] = { status: 409, code: 'role_name_taken' };
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Role list' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'New role' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'New role' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Name'), 'custom');
    await user.click(dialog.getByRole('button', { name: 'Create role' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'A role with this name already exists.',
    );
  });

  it('explains the locked permissions of the administration role', async () => {
    install(ALL_PERMISSIONS);
    world.fail['PATCH /roles'] = { status: 422, code: 'admin_permissions_locked' };
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('tab', { name: 'Roles' }));
    await openMenu(user, 'Actions for role “admin”', 'Edit');
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Save role' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(/must keep the permissions/);
  });

  it('deletes only an unused custom role, after a confirmation', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Actions for role “editor”' }));
    expect(screen.getByRole('menuitem', { name: 'Delete' })).toBeDisabled();
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('button', { name: 'Actions for role “custom”' }));
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
    const confirm = within(screen.getByRole('dialog', { name: 'Delete the role “custom”?' }));
    await user.click(confirm.getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(callsTo('DELETE', `/roles/${CUSTOM_ID}`)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByText('Ruolo di prova')).toBeNull());
  });

  it('explains a refused deletion', async () => {
    world.fail['DELETE /roles'] = { status: 409, code: 'role_in_use' };
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Actions for role “custom”' }));
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
    const confirm = within(screen.getByRole('dialog'));
    await user.click(confirm.getByRole('button', { name: 'Delete' }));
    expect(await confirm.findByRole('alert')).toHaveTextContent(/assigned to members/i);
  });
});

describe('Team: Sicurezza', () => {
  it('reads the policy, saves it and shows the saved value', async () => {
    install(['settings.manage']);
    const { user } = renderApp('/team');
    const toggle = await screen.findByRole('switch', { name: /Require MFA for all/ });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByText('Settings saved.');
    expect(callsTo('PUT', '/settings/security')[0]?.body).toEqual({ mfa_required_for_all: true });
    expect(world.mfaAll).toBe(true);
    expect(screen.getByRole('switch', { name: /Require MFA for all/ })).toBeChecked();
  });

  it('shows the stored value when it is already on', async () => {
    install(['settings.manage'], { mfaAll: true });
    renderApp('/team');
    expect(await screen.findByRole('switch', { name: /Require MFA for all/ })).toBeChecked();
  });

  it('explains a refusal', async () => {
    install(['settings.manage']);
    world.fail['PUT security'] = { status: 403, code: 'permission_denied' };
    const { user } = renderApp('/team');
    await screen.findByRole('switch', { name: /Require MFA for all/ });
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'You do not have permission for this action.',
    );
  });
});

describe('Team: Registro attività', () => {
  beforeEach(() => install(['audit.read']));

  it('shows time, actor, action, target and details as plain key/value text', async () => {
    world.audit = [
      event(1, {
        action: 'provider.updated',
        target_type: 'provider',
        target_id: 'claude',
        details: {
          changed: ['enabled'],
          enabled: { before: true, after: false },
          note: '<script>window.__pwned = true</script><img src=x onerror="window.__pwned=true">',
        },
      }),
      event(2, { actor_id: null, actor_username: null, details: {} }),
    ];
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Audit log events' });
    const rows = within(table).getAllByRole('row');
    expect(rows[1]).toHaveTextContent('alice');
    expect(rows[1]).toHaveTextContent('provider.updated');
    expect(rows[1]).toHaveTextContent('provider claude');
    expect(rows[1]).toHaveTextContent('changed: ["enabled"]');
    expect(rows[1]).toHaveTextContent('enabled: {"before":true,"after":false}');
    // The hostile value is text, never markup.
    expect(rows[1]).toHaveTextContent('<script>window.__pwned = true</script>');
    expect(table.querySelector('script')).toBeNull();
    expect(table.querySelector('img')).toBeNull();
    expect((window as unknown as { __pwned?: boolean }).__pwned).toBeUndefined();
    expect(rows[2]).toHaveTextContent('system');
    expect(rows[2]).toHaveTextContent('—');
  });

  it('tags the rows done through an API key, in the row and in its details', async () => {
    world.audit = [event(1, { api_key_public_id: 'ab12cd34', details: {} }), event(2)];
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Audit log events' });
    const rows = within(table).getAllByRole('row');
    expect(within(rows[1]!).getByText('key ab12cd34')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('Done with API key ab12cd34')).toBeInTheDocument();
    expect(rows[2]).not.toHaveTextContent(/key/i);
  });

  it('filters by actor, action, target type and date range through the filter bar, then resets', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Audit log events' });
    await user.type(screen.getByRole('searchbox', { name: 'Author (username)' }), 'alice{Enter}');
    await user.click(screen.getByRole('button', { name: 'Filters · 1' }));
    const filters = within(await screen.findByRole('dialog', { name: 'Search filters' }));
    await waitFor(() => expect(filters.getByLabelText('Action')).toBeEnabled());
    await chooseOption(user, filters.getByLabelText('Action'), 'user.created');
    await chooseOption(user, filters.getByLabelText('Target type'), 'user');
    await user.type(filters.getByLabelText('From'), '2026-12-01');
    await user.type(filters.getByLabelText('To'), '2026-12-20');

    await waitFor(() => {
      const last = callsTo('GET', '/audit').pop()!;
      expect(last.query['actor']).toBe('alice');
      expect(last.query['action']).toBe('user.created');
      expect(last.query['target_type']).toBe('user');
      expect(new Date(last.query['from']!).getTime()).toBe(
        new Date('2026-12-01T00:00:00').getTime(),
      );
      expect(new Date(last.query['to']!).getTime()).toBe(
        new Date('2026-12-20T23:59:59.999').getTime(),
      );
      expect(last.query['offset']).toBe('0');
    });

    // A chip removes one filter.
    await user.click(screen.getByRole('button', { name: 'Remove filter Action: user.created' }));
    await waitFor(() => expect(callsTo('GET', '/audit').pop()!.query['action']).toBeUndefined());

    await user.click(screen.getByRole('button', { name: 'Clear filters' }));
    await waitFor(() => {
      const last = callsTo('GET', '/audit').pop()!;
      expect(last.query['actor']).toBeUndefined();
      expect(last.query['target_type']).toBeUndefined();
    });
    expect(screen.getByRole('searchbox', { name: 'Author (username)' })).toHaveValue('');
  });

  it('refuses an inverted date range without asking the server', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Audit log events' });
    await user.click(screen.getByRole('button', { name: 'Filters' }));
    const filters = within(await screen.findByRole('dialog', { name: 'Search filters' }));
    await user.type(filters.getByLabelText('From'), '2026-12-20');
    const before = callsTo('GET', '/audit').length;
    await user.type(filters.getByLabelText('To'), '2026-12-01');
    expect(await screen.findByText('The start date is after the end date.')).toBeInTheDocument();
    expect(callsTo('GET', '/audit').length).toBe(before);
  });

  it('pages through the events', async () => {
    world.audit = Array.from({ length: 30 }, (_, i) => event(i + 1, { target_id: `t-${i + 1}` }));
    const { user } = renderApp('/team');
    await screen.findByText('1–25 of 30');
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await screen.findByText('26–30 of 30');
    expect(callsTo('GET', '/audit').pop()?.query['offset']).toBe('25');
    expect(screen.getAllByRole('row')).toHaveLength(6);
  });

  it('keeps working, with the filters off, when the action list is unavailable', async () => {
    server.use(
      http.get('/api/v1/audit/actions', () =>
        HttpResponse.json(errorBody('boom'), { status: 500 }),
      ),
    );
    const { user } = renderApp('/team');
    expect(await screen.findByText(/The list of actions is not available/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Filters' }));
    expect(await screen.findByLabelText('Action')).toBeDisabled();
    expect(screen.getByRole('table', { name: 'Audit log events' })).toBeInTheDocument();
  });

  it('shows an empty result in words', async () => {
    world.audit = [];
    renderApp('/team');
    expect(await screen.findByText('No event matches the filters.')).toBeInTheDocument();
  });
});

describe('Team: context menus and detail', () => {
  it('opens the member menu with right click and Shift+F10, and runs an action', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Member list' });
    const row = (await within(table).findByText('Bruno Verdi')).closest('tr')!;

    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Member actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Change role', 'Change e-mail', 'Deactivate', 'Reset password', 'Reset MFA']);
    await user.keyboard('{Escape}');

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Change role' }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('offers no e-mail or password change on one’s own row', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Member list' });
    const own = within(table)
      .getByText(/\(you\)/)
      .closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: own });
    const menu = await screen.findByRole('menu', { name: 'Member actions' });
    expect(within(menu).queryByRole('menuitem', { name: 'Change e-mail' })).toBeNull();
    expect(within(menu).queryByRole('menuitem', { name: 'Reset password' })).toBeNull();
  });

  it("changes a member's e-mail address", async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    await openMenu(user, 'Actions for Bruno Verdi', 'Change e-mail');
    const field = await screen.findByLabelText('E-mail address');
    await user.clear(field);
    await user.type(field, 'bruno@example.org');
    await user.click(screen.getByRole('button', { name: 'Save address' }));
    await waitFor(() => expect(callsTo('PATCH', `/users/${BRUNO_ID}`)).toHaveLength(1));
    expect(callsTo('PATCH', `/users/${BRUNO_ID}`)[0]!.body).toEqual({ email: 'bruno@example.org' });
  });

  it('does not offer the member menu to a role without users.manage', async () => {
    install(['roles.manage']);
    renderApp('/team');
    await screen.findByRole('tab', { name: 'Roles' });
    expect(screen.queryByRole('table', { name: 'Member list' })).not.toBeInTheDocument();
  });

  it('shows the detail card and the permissions of the role of the selected member', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Member list' });
    await user.click((await within(table).findByText('Bruno Verdi')).closest('tr')!);
    const card = await screen.findByRole('region', { name: 'Member detail' });
    expect(within(card).getByRole('heading', { name: 'Bruno Verdi' })).toBeInTheDocument();
    expect(within(card).getByRole('button', { name: 'Change role' })).toBeEnabled();
    expect(screen.getByRole('heading', { name: /^Permissions of “/ })).toBeInTheDocument();
  });

  it('opens the role menu with right click and keeps delete disabled for a role in use', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('tab', { name: 'Roles' }));
    const table = await screen.findByRole('table', { name: 'Role list' });
    const row = (await within(table).findByText('editor')).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Role actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Delete' })).toBeDisabled();
    expect(within(menu).getByRole('menuitem', { name: 'Edit' })).toBeEnabled();
  });

  it('filters the audit log by the actor of a row from its context menu', async () => {
    install(['audit.read']);
    world.audit = [event(1, {})];
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Audit log events' });
    await user.pointer({ keys: '[MouseRight]', target: within(table).getAllByRole('row')[1]! });
    await user.click(await screen.findByRole('menuitem', { name: 'Filter by this author' }));
    await waitFor(() => expect(callsTo('GET', '/audit').pop()!.query['actor']).toBe('alice'));
    expect(screen.getByRole('button', { name: /Remove filter Author/ })).toBeInTheDocument();
  });
});

describe('Team: team work permissions', () => {
  it('describes the four of them in Italian, grouped by area', () => {
    const names = ['comments.write', 'comments.moderate', 'documents.review', 'templates.manage'];
    render(
      <PermissionMatrix
        catalogue={names.map((name) => ({ name, description: 'english' }))}
        selected={[]}
        held={names}
        readOnly={false}
        onChange={() => {}}
      />,
    );
    expect(screen.getByRole('group', { name: 'Comments' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Session templates' })).toBeInTheDocument();
    expect(screen.getAllByRole('checkbox')).toHaveLength(4);
    expect(screen.queryByText('english')).not.toBeInTheDocument();
  });
});

describe('Team: deleting a user', () => {
  const WITH_DELETE = [...ALL_PERMISSIONS, 'users.delete'];
  let deletions: unknown[] = [];

  function serveDeletion(
    extra: Partial<DeletionPreview> = {},
    failure: { status: number; code: string } | null = null,
  ) {
    deletions = [];
    server.use(
      http.get('/api/v1/users/:id/deletion-preview', ({ params }) =>
        HttpResponse.json({
          user_id: String(params['id']),
          username: 'bruno',
          display_name: 'Bruno Verdi',
          shared_documents: 4,
          shared_sessions: 2,
          shared_templates: 1,
          comments: 7,
          active_logins: 3,
          active_keys: 5,
          mfa_required: false,
          password_required: true,
          ...extra,
        } satisfies DeletionPreview),
      ),
      http.post('/api/v1/users/:id/delete', async ({ request, params }) => {
        deletions.push(await request.json());
        if (failure) {
          return HttpResponse.json(errorBody(failure.code), { status: failure.status });
        }
        world.users = world.users.filter((u) => u.id !== params['id']);
        return new HttpResponse(null, { status: 204 });
      }),
    );
  }

  const openDialog = async (user: User_) => {
    await openMenu(user, 'Actions for Bruno Verdi', 'Delete user');
    return within(await screen.findByRole('dialog', { name: 'Delete Bruno Verdi?' }));
  };

  it('is not offered without users.delete', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Actions for Bruno Verdi' }));
    expect(screen.queryByRole('menuitem', { name: 'Delete user' })).toBeNull();
  });

  it('is on the right-click menu and in the detail, never for oneself', async () => {
    install(WITH_DELETE);
    serveDeletion();
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Member list' });
    fireEvent.contextMenu(within(table).getByText('Bruno Verdi'));
    expect(screen.getByRole('menuitem', { name: 'Delete user' })).toBeEnabled();
    await user.keyboard('{Escape}');

    await user.click(within(table).getByText('Bruno Verdi'));
    const detail = screen.getByRole('region', { name: 'Member detail' });
    expect(within(detail).getByRole('button', { name: 'Delete user' })).toBeEnabled();

    await user.click(within(table).getByText('alice'));
    expect(screen.getByRole('button', { name: 'Delete user' })).toBeDisabled();
  });

  it('shows what stays with counts, states what is destroyed without any, and deletes', async () => {
    install(WITH_DELETE);
    serveDeletion();
    const { user } = renderApp('/team');
    const dialog = await openDialog(user);
    await dialog.findByText('Shared documents');
    const node = screen.getByRole('dialog');
    expect(node).toHaveTextContent('under the name “Deleted user”');
    expect(node).toHaveTextContent(/Shared documents\s*4/);
    expect(node).toHaveTextContent(/Shared sessions\s*2/);
    expect(node).toHaveTextContent(/Shared session templates\s*1/);
    expect(node).toHaveTextContent(/Comments\s*7/);
    const destroyed = dialog.getByText(/Personal documents, private sessions/);
    expect(destroyed).toHaveTextContent('for good and cannot be recovered');
    expect(destroyed.textContent).not.toMatch(/\d/);

    const confirm = dialog.getByRole('button', { name: 'Delete for good' });
    expect(confirm).toBeDisabled();
    await user.type(dialog.getByLabelText('Your current password'), 'pw-di-prova');
    await user.click(confirm);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(deletions).toEqual([{ current_password: 'pw-di-prova' }]);
    await waitFor(() => expect(screen.queryByText('Bruno Verdi')).toBeNull());
  });

  it('asks for a code when the preview says so, and explains a 409 that can be repeated', async () => {
    install(WITH_DELETE);
    serveDeletion(
      { mfa_required: true, password_required: false },
      { status: 409, code: 'answer_in_progress' },
    );
    const { user } = renderApp('/team');
    const dialog = await openDialog(user);
    const code = await dialog.findByLabelText('Your verification code');
    expect(dialog.queryByLabelText('Your current password')).toBeNull();
    await user.type(code, '123 456');
    await user.click(dialog.getByRole('button', { name: 'Delete for good' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'The account is already closed, but one of its answers is still in progress: repeat the deletion in a few moments.',
    );
    expect(deletions).toEqual([{ mfa_code: '123456' }]);
    // A used code is not sent again: a new one is typed before repeating.
    expect(code).toHaveValue('');
    await user.type(code, '654321');
    expect(dialog.getByRole('button', { name: 'Delete for good' })).toBeEnabled();
  });

  it('names the permission in the role matrix', () => {
    render(
      <PermissionMatrix
        catalogue={[{ name: 'users.delete', description: 'Delete users' }]}
        selected={[]}
        held={[]}
        readOnly={false}
        onChange={() => undefined}
      />,
    );
    expect(
      screen.getByRole('checkbox', { name: /Permanently delete users/ }),
    ).toHaveAccessibleDescription(/also requires users\.manage/);
  });
});

describe('Team: users.delete needs users.manage', () => {
  it('explains the refusal of the server when the role is saved', async () => {
    install(ALL_PERMISSIONS);
    server.use(
      http.post('/api/v1/roles', () =>
        HttpResponse.json(
          {
            detail: {
              code: 'delete_requires_manage',
              message: 'A role with users.delete also needs users.manage',
            },
          },
          { status: 422 },
        ),
      ),
    );
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('tab', { name: 'Roles' }));
    await screen.findByRole('table', { name: 'Role list' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'New role' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'New role' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Name'), 'pulizia');
    await user.click(dialog.getByRole('button', { name: 'Create role' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'To delete users the role must also be able to manage them',
    );
  });
});
