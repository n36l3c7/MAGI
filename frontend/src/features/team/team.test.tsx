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
    [['users.manage'], ['Membri', 'Utenti eliminati']],
    [['roles.manage'], ['Ruoli']],
    [['settings.manage'], ['Sicurezza']],
    [['audit.read'], ['Registro attività']],
    [
      ['users.manage', 'roles.manage', 'settings.manage', 'audit.read'],
      ['Membri', 'Utenti eliminati', 'Ruoli', 'Sicurezza', 'Registro attività'],
    ],
    [
      ['users.manage', 'audit.read'],
      ['Membri', 'Utenti eliminati', 'Registro attività'],
    ],
  ])('with %j shows the tabs %j', async (permissions, tabs) => {
    install(permissions);
    renderApp('/team');
    const list = await screen.findByRole('tablist', { name: 'Sezioni del team' });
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
      await screen.findByRole('heading', { name: 'Accesso non consentito', level: 1 }),
    ).toBeInTheDocument();
  });
});

describe('Team: Membri', () => {
  beforeEach(() => install(ALL_PERMISSIONS));

  it('lists members with role, state, MFA and last login', async () => {
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Elenco dei membri' });
    await waitFor(() => expect(within(table).getAllByRole('row')[2]).toHaveTextContent('editor'));
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(4);
    expect(rows[1]).toHaveTextContent('Alice Rossi (tu)');
    expect(rows[1]).toHaveTextContent('Attiva');
    expect(rows[2]).toHaveTextContent('Bruno Verdi');
    expect(rows[2]).toHaveTextContent('Deve cambiare la password');
    expect(rows[2]).toHaveTextContent('Non attiva');
    expect(rows[2]).toHaveTextContent('Mai');
    expect(rows[3]).toHaveTextContent('Disattivato');
    expect(rows[3]).toHaveTextContent('admin');
  });

  it('creates a member and shows the temporary password once, until it is handed over', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Nuovo membro' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Nome utente'), 'dario');
    await user.type(form.getByLabelText('Nome visualizzato'), 'Dario Gialli');
    await chooseOption(user, form.getByLabelText('Ruolo'), 'editor');
    await user.click(form.getByRole('button', { name: 'Crea il membro' }));

    const dialog = within(
      await screen.findByRole('dialog', { name: /Password temporanea di Dario Gialli/ }),
    );
    const sent = callsTo('POST', '/users')[0]!.body as Record<string, string>;
    expect(sent['password']).toHaveLength(22);
    expect(sent['username']).toBe('dario');
    expect(sent['role_id']).toBe(EDITOR_ID);
    expect(dialog.getByText(sent['password']!)).toBeInTheDocument();

    // It cannot be dismissed without confirming the handover.
    const done = dialog.getByRole('button', { name: 'Ho finito' });
    expect(done).toBeDisabled();
    await user.click(dialog.getByRole('button', { name: 'Chiudi' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(/Conferma di averla consegnata/);
    expect(screen.getByRole('dialog', { name: /Password temporanea/ })).toBeInTheDocument();

    await user.click(dialog.getByRole('checkbox', { name: 'L’ho consegnata al membro' }));
    expect(done).toBeEnabled();
    await user.click(done);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    // Gone from the page, and the list now shows the new member.
    expect(document.body.textContent).not.toContain(sent['password']);
    expect(await screen.findByText('Dario Gialli')).toBeInTheDocument();
  });

  it('checks the create form before sending anything', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Nuovo membro' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Nome utente'), '-bad name');
    await user.click(form.getByRole('button', { name: 'Crea il membro' }));
    expect(await form.findByText(/Il nome utente ammette/)).toBeInTheDocument();
    expect(form.getByText('Inserisci il nome visualizzato.')).toBeInTheDocument();
    expect(form.getByText('Scegli un ruolo.')).toBeInTheDocument();
    expect(callsTo('POST', '/users')).toHaveLength(0);
  });

  it('disables roles whose permissions the actor does not hold, with the reason', async () => {
    install(['users.manage', 'roles.manage', 'sessions.use', 'documents.read_shared']);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Nuovo membro' }));
    const select = within(screen.getByRole('dialog')).getByLabelText('Ruolo');
    const options = await openSelect(user, select);
    const admin = options.find((o) =>
      /admin \(permessi che non possiedi\)/.test(o.textContent ?? ''),
    );
    expect(admin).toHaveAttribute('aria-disabled', 'true');
    expect(options.find((o) => o.textContent === 'editor')).not.toHaveAttribute('aria-disabled');
  });

  it.each([
    ['username_taken', 409, /nome utente è già in uso/],
    ['insufficient_privilege', 403, /permessi che non possiedi/],
  ])('explains the create refusal %s', async (code, status, text) => {
    world.fail['POST /users'] = { status, code };
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Nuovo membro' }));
    const form = within(screen.getByRole('dialog'));
    await user.type(form.getByLabelText('Nome utente'), 'dario');
    await user.type(form.getByLabelText('Nome visualizzato'), 'Dario');
    await chooseOption(user, form.getByLabelText('Ruolo'), 'editor');
    await user.click(form.getByRole('button', { name: 'Crea il membro' }));
    expect(await form.findByRole('alert')).toHaveTextContent(text);
    expect(screen.queryByRole('dialog', { name: /Password temporanea/ })).toBeNull();
  });

  it('changes a role', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Bruno Verdi', 'Cambia ruolo');
    const dialog = within(screen.getByRole('dialog'));
    await chooseOption(user, dialog.getByLabelText('Ruolo'), 'admin');
    await user.click(dialog.getByRole('button', { name: 'Assegna il ruolo' }));
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${BRUNO_ID}`)[0]?.body).toEqual({ role_id: ADMIN_ID }),
    );
  });

  it('explains an escalation refusal when changing a role', async () => {
    world.fail['PATCH /users'] = { status: 403, code: 'insufficient_privilege' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Bruno Verdi', 'Cambia ruolo');
    const dialog = within(screen.getByRole('dialog'));
    await chooseOption(user, dialog.getByLabelText('Ruolo'), 'admin');
    await user.click(dialog.getByRole('button', { name: 'Assegna il ruolo' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'Non puoi concedere o modificare permessi che non possiedi',
    );
  });

  it('cannot change or deactivate yourself from the menu', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Azioni per Alice Rossi' }));
    expect(screen.getByRole('menuitem', { name: 'Cambia ruolo' })).toBeDisabled();
    expect(screen.getByRole('menuitem', { name: 'Disattiva' })).toBeDisabled();
    expect(screen.getByRole('menuitem', { name: 'Reimposta la MFA' })).toBeEnabled();
  });

  it('deactivates after a confirmation and explains the last-manager refusal', async () => {
    world.fail['PATCH /users'] = { status: 409, code: 'last_user_manager' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Bruno Verdi', 'Disattiva');
    const dialog = within(screen.getByRole('dialog', { name: 'Disattivare Bruno Verdi?' }));
    await user.click(dialog.getByRole('button', { name: 'Disattiva' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'Deve restare almeno un utente attivo che possa gestire i membri.',
    );
    expect(callsTo('PATCH', `/users/${BRUNO_ID}`)[0]?.body).toEqual({ is_active: false });
  });

  it('explains the last role manager refusal too', async () => {
    world.fail['PATCH /users'] = { status: 409, code: 'last_role_manager' };
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Bruno Verdi', 'Disattiva');
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Disattiva' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(/gestire i ruoli/);
  });

  it('reactivates a member', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Carla Neri', 'Riattiva');
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Riattiva' }));
    await waitFor(() =>
      expect(callsTo('PATCH', `/users/${CARLA_ID}`)[0]?.body).toEqual({ is_active: true }),
    );
  });

  it('resets a password and shows the new one once', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Bruno Verdi', 'Reimposta la password');
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Reimposta la password' }),
    );
    const reveal = within(
      await screen.findByRole('dialog', { name: /Nuova password temporanea di Bruno Verdi/ }),
    );
    const sent = callsTo('POST', `/users/${BRUNO_ID}/reset-password`)[0]!.body as {
      password: string;
    };
    expect(reveal.getByText(sent.password)).toBeInTheDocument();
    expect(reveal.getByRole('button', { name: 'Ho finito' })).toBeDisabled();
    await user.click(reveal.getByRole('checkbox'));
    await user.click(reveal.getByRole('button', { name: 'Ho finito' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(document.body.textContent).not.toContain(sent.password);
  });

  it('resets the MFA after a confirmation', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per Alice Rossi', 'Reimposta la MFA');
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Reimposta la MFA' }),
    );
    await waitFor(() => expect(callsTo('POST', `/users/${ME_ID}/reset-mfa`)).toHaveLength(1));
  });
});

describe('Team: Membri without roles.manage', () => {
  it('uses the brief role list: every role is named and offered', async () => {
    install(['users.manage']);
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Elenco dei membri' });
    await waitFor(() =>
      expect(within(screen.getByRole('table')).getAllByRole('row')[3]).toHaveTextContent('admin'),
    );
    expect(screen.queryByText(/Senza il permesso di gestione dei ruoli/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Nuovo membro' }));
    const select = within(screen.getByRole('dialog')).getByLabelText('Ruolo');
    await openSelect(user, select);
    await waitFor(() => expect(screen.getAllByRole('option')).toHaveLength(4));
    const options = screen.getAllByRole('option');
    expect(options.find((o) => o.textContent === 'admin')).not.toHaveAttribute('aria-disabled');
    expect(options.find((o) => o.textContent === 'custom')).not.toHaveAttribute('aria-disabled');
    // The backend refuses an escalation; the Ruoli tab is not offered.
    expect(screen.queryByRole('tab', { name: 'Ruoli' })).toBeNull();
  });
});

describe('Team: Ruoli', () => {
  beforeEach(() =>
    install(['roles.manage', 'sessions.use', 'documents.read_shared', 'audit.read']),
  );

  it('lists roles with members, MFA and permission counts', async () => {
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Elenco dei ruoli' });
    const rows = within(table).getAllByRole('row');
    expect(rows[1]).toHaveTextContent('editor');
    expect(rows[1]).toHaveTextContent('Di sistema');
    expect(rows[3]).toHaveTextContent('custom');
    expect(rows[3]).toHaveTextContent('Ruolo di prova');
    expect(rows[3]).toHaveTextContent('1 permessi');
  });

  it('shows the matrix by area; permissions the editor lacks are disabled with the reason', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Elenco dei ruoli' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Nuovo ruolo' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Nuovo ruolo' }));
    const dialog = within(screen.getByRole('dialog'));
    const matrix = dialog.getByRole('group', { name: 'Matrice dei permessi' });
    expect(within(matrix).getByRole('group', { name: 'Documenti' })).toBeInTheDocument();
    expect(within(matrix).getByRole('group', { name: 'Provider' })).toBeInTheDocument();
    const sessions = within(matrix).getByRole('checkbox', {
      name: /Creare e usare sessioni di chat/,
    });
    expect(sessions).toBeEnabled();
    const providers = within(matrix).getByRole('checkbox', {
      name: /Gestire i provider di modelli/,
    });
    expect(providers).toBeDisabled();
    expect(providers).toHaveAccessibleDescription(/Non possiedi questo permesso/);
    expect(sessions).toHaveAccessibleDescription('sessions.use');
  });

  it('creates a custom role', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Elenco dei ruoli' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Nuovo ruolo' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Nuovo ruolo' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Nome'), 'analista');
    await user.click(dialog.getByRole('checkbox', { name: /Creare e usare sessioni di chat/ }));
    await user.click(dialog.getByRole('switch', { name: /MFA obbligatoria/ }));
    await user.click(dialog.getByRole('button', { name: 'Crea il ruolo' }));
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

  it('keeps a system role’s name fixed but lets the rest be edited', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per il ruolo «editor»', 'Modifica');
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByLabelText('Nome')).toBeDisabled();
    await user.click(dialog.getByRole('switch', { name: /MFA obbligatoria/ }));
    await user.click(dialog.getByRole('button', { name: 'Salva il ruolo' }));
    await waitFor(() => {
      const body = callsTo('PATCH', `/roles/${EDITOR_ID}`)[0]?.body as Record<string, unknown>;
      expect(body['mfa_required']).toBe(true);
      expect('name' in body).toBe(false);
    });
  });

  it('shows a role with permissions the editor does not hold read only', async () => {
    const { user } = renderApp('/team');
    await openMenu(user, 'Azioni per il ruolo «admin»', 'Modifica');
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText(/contiene permessi che non possiedi/i)).toBeInTheDocument();
    expect(dialog.queryByRole('button', { name: 'Salva il ruolo' })).toBeNull();
    expect(dialog.getByLabelText('Nome')).toBeDisabled();
    dialog.getAllByRole('checkbox').forEach((box) => expect(box).toBeDisabled());
  });

  it('explains a name clash', async () => {
    world.fail['POST /roles'] = { status: 409, code: 'role_name_taken' };
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Elenco dei ruoli' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Nuovo ruolo' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Nuovo ruolo' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Nome'), 'custom');
    await user.click(dialog.getByRole('button', { name: 'Crea il ruolo' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'Esiste già un ruolo con questo nome.',
    );
  });

  it('explains the locked permissions of the administration role', async () => {
    install(ALL_PERMISSIONS);
    world.fail['PATCH /roles'] = { status: 422, code: 'admin_permissions_locked' };
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('tab', { name: 'Ruoli' }));
    await openMenu(user, 'Azioni per il ruolo «admin»', 'Modifica');
    const dialog = within(screen.getByRole('dialog'));
    await user.click(dialog.getByRole('button', { name: 'Salva il ruolo' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(/deve mantenere i permessi/);
  });

  it('deletes only an unused custom role, after a confirmation', async () => {
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Azioni per il ruolo «editor»' }));
    expect(screen.getByRole('menuitem', { name: 'Elimina' })).toBeDisabled();
    await user.keyboard('{Escape}');
    await user.click(screen.getByRole('button', { name: 'Azioni per il ruolo «custom»' }));
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const confirm = within(screen.getByRole('dialog', { name: 'Eliminare il ruolo «custom»?' }));
    await user.click(confirm.getByRole('button', { name: 'Elimina' }));
    await waitFor(() => expect(callsTo('DELETE', `/roles/${CUSTOM_ID}`)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByText('Ruolo di prova')).toBeNull());
  });

  it('explains a refused deletion', async () => {
    world.fail['DELETE /roles'] = { status: 409, code: 'role_in_use' };
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Azioni per il ruolo «custom»' }));
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const confirm = within(screen.getByRole('dialog'));
    await user.click(confirm.getByRole('button', { name: 'Elimina' }));
    expect(await confirm.findByRole('alert')).toHaveTextContent(/assegnato a dei membri/);
  });
});

describe('Team: Sicurezza', () => {
  it('reads the policy, saves it and shows the saved value', async () => {
    install(['settings.manage']);
    const { user } = renderApp('/team');
    const toggle = await screen.findByRole('switch', { name: /Richiedi la MFA a tutti/ });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    await screen.findByText('Impostazioni salvate.');
    expect(callsTo('PUT', '/settings/security')[0]?.body).toEqual({ mfa_required_for_all: true });
    expect(world.mfaAll).toBe(true);
    expect(screen.getByRole('switch', { name: /Richiedi la MFA a tutti/ })).toBeChecked();
  });

  it('shows the stored value when it is already on', async () => {
    install(['settings.manage'], { mfaAll: true });
    renderApp('/team');
    expect(await screen.findByRole('switch', { name: /Richiedi la MFA a tutti/ })).toBeChecked();
  });

  it('explains a refusal', async () => {
    install(['settings.manage']);
    world.fail['PUT security'] = { status: 403, code: 'permission_denied' };
    const { user } = renderApp('/team');
    await screen.findByRole('switch', { name: /Richiedi la MFA a tutti/ });
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Non hai i permessi per questa azione.',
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
    const table = await screen.findByRole('table', { name: 'Eventi del registro attività' });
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
    expect(rows[2]).toHaveTextContent('sistema');
    expect(rows[2]).toHaveTextContent('—');
  });

  it('tags the rows done through an API key, in the row and in its details', async () => {
    world.audit = [event(1, { api_key_public_id: 'ab12cd34', details: {} }), event(2)];
    renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Eventi del registro attività' });
    const rows = within(table).getAllByRole('row');
    expect(within(rows[1]!).getByText('chiave ab12cd34')).toBeInTheDocument();
    expect(within(rows[1]!).getByText('Fatto con la chiave API ab12cd34')).toBeInTheDocument();
    expect(rows[2]).not.toHaveTextContent(/chiave/i);
  });

  it('filters by actor, action, target type and date range through the filter bar, then resets', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Eventi del registro attività' });
    await user.type(
      screen.getByRole('searchbox', { name: 'Autore (nome utente)' }),
      'alice{Enter}',
    );
    await user.click(screen.getByRole('button', { name: 'Filtri · 1' }));
    const filters = within(await screen.findByRole('dialog', { name: 'Filtri di ricerca' }));
    await waitFor(() => expect(filters.getByLabelText('Azione')).toBeEnabled());
    await chooseOption(user, filters.getByLabelText('Azione'), 'user.created');
    await chooseOption(user, filters.getByLabelText('Tipo di destinazione'), 'user');
    await user.type(filters.getByLabelText('Dal'), '2026-12-01');
    await user.type(filters.getByLabelText('Al'), '2026-12-20');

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
    await user.click(
      screen.getByRole('button', { name: 'Rimuovi il filtro Azione: user.created' }),
    );
    await waitFor(() => expect(callsTo('GET', '/audit').pop()!.query['action']).toBeUndefined());

    await user.click(screen.getByRole('button', { name: 'Azzera i filtri' }));
    await waitFor(() => {
      const last = callsTo('GET', '/audit').pop()!;
      expect(last.query['actor']).toBeUndefined();
      expect(last.query['target_type']).toBeUndefined();
    });
    expect(screen.getByRole('searchbox', { name: 'Autore (nome utente)' })).toHaveValue('');
  });

  it('refuses an inverted date range without asking the server', async () => {
    const { user } = renderApp('/team');
    await screen.findByRole('table', { name: 'Eventi del registro attività' });
    await user.click(screen.getByRole('button', { name: 'Filtri' }));
    const filters = within(await screen.findByRole('dialog', { name: 'Filtri di ricerca' }));
    await user.type(filters.getByLabelText('Dal'), '2026-12-20');
    const before = callsTo('GET', '/audit').length;
    await user.type(filters.getByLabelText('Al'), '2026-12-01');
    expect(await screen.findByText('La data iniziale è dopo quella finale.')).toBeInTheDocument();
    expect(callsTo('GET', '/audit').length).toBe(before);
  });

  it('pages through the events', async () => {
    world.audit = Array.from({ length: 30 }, (_, i) => event(i + 1, { target_id: `t-${i + 1}` }));
    const { user } = renderApp('/team');
    await screen.findByText('1–25 di 30');
    await user.click(screen.getByRole('button', { name: 'Pagina successiva' }));
    await screen.findByText('26–30 di 30');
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
    expect(await screen.findByText(/L’elenco delle azioni non è disponibile/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Filtri' }));
    expect(await screen.findByLabelText('Azione')).toBeDisabled();
    expect(screen.getByRole('table', { name: 'Eventi del registro attività' })).toBeInTheDocument();
  });

  it('shows an empty result in words', async () => {
    world.audit = [];
    renderApp('/team');
    expect(await screen.findByText('Nessun evento corrisponde ai filtri.')).toBeInTheDocument();
  });
});

describe('Team: context menus and detail', () => {
  it('opens the member menu with right click and Shift+F10, and runs an action', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Elenco dei membri' });
    const row = (await within(table).findByText('Bruno Verdi')).closest('tr')!;

    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul membro' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Cambia ruolo', 'Disattiva', 'Reimposta la password', 'Reimposta la MFA']);
    await user.keyboard('{Escape}');

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Cambia ruolo' }));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('does not offer the member menu to a role without users.manage', async () => {
    install(['roles.manage']);
    renderApp('/team');
    await screen.findByRole('tab', { name: 'Ruoli' });
    expect(screen.queryByRole('table', { name: 'Elenco dei membri' })).not.toBeInTheDocument();
  });

  it('shows the detail card and the permissions of the role of the selected member', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Elenco dei membri' });
    await user.click((await within(table).findByText('Bruno Verdi')).closest('tr')!);
    const card = await screen.findByRole('region', { name: 'Dettaglio del membro' });
    expect(within(card).getByRole('heading', { name: 'Bruno Verdi' })).toBeInTheDocument();
    expect(within(card).getByRole('button', { name: 'Cambia ruolo' })).toBeEnabled();
    expect(screen.getByRole('heading', { name: /^Permessi di «/ })).toBeInTheDocument();
  });

  it('opens the role menu with right click and keeps delete disabled for a role in use', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('tab', { name: 'Ruoli' }));
    const table = await screen.findByRole('table', { name: 'Elenco dei ruoli' });
    const row = (await within(table).findByText('editor')).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul ruolo' });
    expect(within(menu).getByRole('menuitem', { name: 'Elimina' })).toBeDisabled();
    expect(within(menu).getByRole('menuitem', { name: 'Modifica' })).toBeEnabled();
  });

  it('filters the audit log by the actor of a row from its context menu', async () => {
    install(['audit.read']);
    world.audit = [event(1, {})];
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Eventi del registro attività' });
    await user.pointer({ keys: '[MouseRight]', target: within(table).getAllByRole('row')[1]! });
    await user.click(await screen.findByRole('menuitem', { name: 'Filtra per questo autore' }));
    await waitFor(() => expect(callsTo('GET', '/audit').pop()!.query['actor']).toBe('alice'));
    expect(screen.getByRole('button', { name: /Rimuovi il filtro Autore/ })).toBeInTheDocument();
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
    expect(screen.getByRole('group', { name: 'Commenti' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Modelli di sessione' })).toBeInTheDocument();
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
      http.delete('/api/v1/users/:id', async ({ request, params }) => {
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
    await openMenu(user, 'Azioni per Bruno Verdi', 'Elimina utente');
    return within(await screen.findByRole('dialog', { name: 'Eliminare Bruno Verdi?' }));
  };

  it('is not offered without users.delete', async () => {
    install(ALL_PERMISSIONS);
    const { user } = renderApp('/team');
    await user.click(await screen.findByRole('button', { name: 'Azioni per Bruno Verdi' }));
    expect(screen.queryByRole('menuitem', { name: 'Elimina utente' })).toBeNull();
  });

  it('is on the right-click menu and in the detail, never for oneself', async () => {
    install(WITH_DELETE);
    serveDeletion();
    const { user } = renderApp('/team');
    const table = await screen.findByRole('table', { name: 'Elenco dei membri' });
    fireEvent.contextMenu(within(table).getByText('Bruno Verdi'));
    expect(screen.getByRole('menuitem', { name: 'Elimina utente' })).toBeEnabled();
    await user.keyboard('{Escape}');

    await user.click(within(table).getByText('Bruno Verdi'));
    const detail = screen.getByRole('region', { name: 'Dettaglio del membro' });
    expect(within(detail).getByRole('button', { name: 'Elimina utente' })).toBeEnabled();

    await user.click(within(table).getByText('alice'));
    expect(screen.getByRole('button', { name: 'Elimina utente' })).toBeDisabled();
  });

  it('shows what stays with counts, states what is destroyed without any, and deletes', async () => {
    install(WITH_DELETE);
    serveDeletion();
    const { user } = renderApp('/team');
    const dialog = await openDialog(user);
    await dialog.findByText('Documenti condivisi');
    const node = screen.getByRole('dialog');
    expect(node).toHaveTextContent('con il nome «Utente eliminato»');
    expect(node).toHaveTextContent(/Documenti condivisi\s*4/);
    expect(node).toHaveTextContent(/Sessioni condivise\s*2/);
    expect(node).toHaveTextContent(/Modelli di sessione condivisi\s*1/);
    expect(node).toHaveTextContent(/Commenti\s*7/);
    const destroyed = dialog.getByText(/I documenti personali, le sessioni private/);
    expect(destroyed).toHaveTextContent('per sempre e non si possono recuperare');
    expect(destroyed.textContent).not.toMatch(/\d/);

    const confirm = dialog.getByRole('button', { name: 'Elimina per sempre' });
    expect(confirm).toBeDisabled();
    await user.type(dialog.getByLabelText('La tua password attuale'), 'pw-di-prova');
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
    const code = await dialog.findByLabelText('Il tuo codice di verifica');
    expect(dialog.queryByLabelText('La tua password attuale')).toBeNull();
    await user.type(code, '123 456');
    await user.click(dialog.getByRole('button', { name: 'Elimina per sempre' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'L’account è già stato chiuso, ma una sua risposta è ancora in corso: ripeti l’eliminazione tra qualche istante.',
    );
    expect(deletions).toEqual([{ mfa_code: '123456' }]);
    // A used code is not sent again: a new one is typed before repeating.
    expect(code).toHaveValue('');
    await user.type(code, '654321');
    expect(dialog.getByRole('button', { name: 'Elimina per sempre' })).toBeEnabled();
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
      screen.getByRole('checkbox', { name: /Eliminare definitivamente gli utenti/ }),
    ).toHaveAccessibleDescription(/richiede anche users\.manage/);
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
    await user.click(await screen.findByRole('tab', { name: 'Ruoli' }));
    await screen.findByRole('table', { name: 'Elenco dei ruoli' });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Nuovo ruolo' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'Nuovo ruolo' }));
    const dialog = within(screen.getByRole('dialog'));
    await user.type(dialog.getByLabelText('Nome'), 'pulizia');
    await user.click(dialog.getByRole('button', { name: 'Crea il ruolo' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'Per eliminare gli utenti il ruolo deve anche poterli gestire',
    );
  });
});
