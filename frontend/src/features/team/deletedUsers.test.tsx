import { screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, makeRole, makeUser, page } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const TAB = 'Deleted users';
const BASE = '*/api/v1';
const ROLE = '66666666-6666-4666-8666-666666666666';

const entry = {
  user_id: 'u-gone',
  username: 'dario',
  display_name: 'Dario Verdi',
  role_id: ROLE,
  role_name: 'Analista',
  deleted_at: '2026-12-01T10:00:00Z',
  deleted_by_name: 'Alice Rossi',
  purge_at: '2026-12-31T10:00:00Z',
  item_count: 2,
  total_bytes: 2048,
  mfa_required: false,
  password_required: true,
  restore_needs_approval: true,
  second_approver_available: true,
  restore_request: null,
  restore_rejection: null,
};
const PASSWORD = 'TemporaryPassword23456';
const asked = {
  id: 'r1',
  user_id: 'u-gone',
  username: 'dario',
  role_id: ROLE,
  role_name: 'Analista',
  requested_by_name: 'Alice Rossi',
  requested_at: '2026-12-02T10:00:00Z',
  expires_at: '2026-12-05T10:00:00Z',
  mine: true,
  may_decide: false,
};
const theirs = { ...asked, mine: false, may_decide: true };
const rejection = {
  rejected_by_name: 'Bruno Neri',
  rejected_at: '2026-12-03T10:00:00Z',
  reason: 'Not needed',
};
const menuLabels = () =>
  within(screen.getByRole('menu'))
    .getAllByRole('menuitem')
    .map((i) => i.textContent);

function open(
  permissions: string[] = ALL_PERMISSIONS,
  first: typeof entry | object = entry,
  failure: string | null = 'username_taken',
  path = '/team',
) {
  mockAuthServer(makeMe({ permissions }));
  const calls: { method: string; path: string; body: unknown }[] = [];
  let entries = [first];
  let restoreError = failure;
  const refused = () => {
    const code = restoreError;
    restoreError = null;
    return code ? HttpResponse.json(errorBody(code), { status: 409 }) : null;
  };
  const back = () => {
    entries = [];
    return HttpResponse.json({ user: makeUser(), temporary_password: PASSWORD });
  };
  server.use(
    http.get(`${BASE}/users`, () => HttpResponse.json(page([makeUser()]))),
    http.get(`${BASE}/roles`, () =>
      HttpResponse.json(page([makeRole({ id: ROLE, name: 'Analista' })])),
    ),
    http.get(`${BASE}/users/deletions`, () => HttpResponse.json(page(entries))),
    http.get(`${BASE}/users/deletions/u-gone/items`, () => {
      calls.push({ method: 'GET', path: 'items', body: null });
      const base = { created_at: entry.deleted_at, updated_at: entry.deleted_at, trashed: false };
      return HttpResponse.json(
        page([
          { ...base, id: 'i1', kind: 'document', title: 'Note private', size: 1024 },
          { ...base, id: 'i2', kind: 'template', title: 'Modello mio', size: null },
        ]),
      );
    }),
    http.post(`${BASE}/users/deletions/u-gone/restore`, async ({ request }) => {
      calls.push({ method: 'POST', path: 'restore', body: await request.json() });
      const no = refused();
      if (no) return no;
      if ('restore_needs_approval' in first && !first.restore_needs_approval) return back();
      entries = [{ ...first, restore_request: asked }];
      return HttpResponse.json(
        { request: asked, second_approver_available: true },
        { status: 202 },
      );
    }),
    http.post(`${BASE}/users/deletions/u-gone/restore-request/approve`, async ({ request: r }) => {
      calls.push({ method: 'POST', path: 'approve', body: await r.json() });
      return failure === 'restore_request_void' ? refused()! : back();
    }),
    http.post(`${BASE}/users/deletions/u-gone/restore-request/reject`, async ({ request: r }) => {
      calls.push({ method: 'POST', path: 'reject', body: await r.json() });
      entries = [{ ...first, restore_request: null, restore_rejection: rejection }];
      return new HttpResponse(null, { status: 204 });
    }),
    http.delete(`${BASE}/users/deletions/u-gone/restore-request`, () => {
      calls.push({ method: 'DELETE', path: 'restore-request', body: null });
      entries = [{ ...first, restore_request: null }];
      return new HttpResponse(null, { status: 204 });
    }),
    http.post(`${BASE}/users/deletions/u-gone/purge`, async ({ request }) => {
      calls.push({ method: 'POST', path: 'purge', body: await request.json() });
      entries = [];
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return { ...renderApp(path), calls };
}

const openTab = async (app: ReturnType<typeof open>) => {
  await app.user.click(await screen.findByRole('tab', { name: TAB }));
  return (await screen.findByText('Dario Verdi')).closest('tr')!;
};

describe('Team: deleted users', () => {
  it('has no tab without users.manage', async () => {
    open(['audit.read', 'users.delete']);
    await screen.findByRole('tab', { name: 'Audit log' });
    expect(screen.queryByRole('tab', { name: TAB })).not.toBeInTheDocument();
  });

  it('lists the kept items as metadata only, asked once', async () => {
    const app = open();
    const row = await openTab(app);
    expect(within(row).getByText('by Alice Rossi')).toBeInTheDocument();
    // The size is there before anything is expanded.
    expect(within(row).getByRole('cell', { name: '2' })).toBeInTheDocument();
    expect(within(row).getByText(/KB|kB|KiB/)).toBeInTheDocument();
    expect(app.calls).toHaveLength(0);
    await app.user.click(within(row).getByRole('button', { name: 'Show items of Dario Verdi' }));
    const kept = await screen.findByRole('table', { name: 'Retained items of Dario Verdi' });
    expect(within(kept).getByText('Note private')).toBeInTheDocument();
    expect(within(kept).getByText('Template')).toBeInTheDocument();
    expect(within(kept).queryByRole('link')).not.toBeInTheDocument();
    expect(app.calls).toHaveLength(1);
  });

  it('requests a restore from the context menu, after a taken name is changed', async () => {
    const app = open();
    const row = await openTab(app);
    await app.user.pointer({ keys: '[MouseRight]', target: row });
    expect(menuLabels()).toEqual(['Show items', 'Request restore', 'Delete now']);
    await app.user.click(screen.getByRole('menuitem', { name: 'Request restore' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(
      dialog.getByText(/They will receive the temporary password; you will not/),
    ).toBeVisible();
    expect(dialog.getByText(/Not restored: second factor/)).toBeInTheDocument();
    expect(dialog.queryByLabelText('Temporary password')).not.toBeInTheDocument();
    const confirm = dialog.getByRole('button', { name: 'Request restore' });
    expect(confirm).toBeDisabled();
    const mine = () => dialog.getByLabelText(/Your current password/, { selector: 'input' });
    await app.user.type(mine(), 'mine');
    await app.user.click(confirm);
    await dialog.findByRole('alert');
    expect(app.calls.at(-1)?.body).toEqual({ current_password: 'mine' });
    await app.user.type(mine(), 'mine');
    await app.user.type(dialog.getByLabelText('Username'), '2');
    await app.user.click(dialog.getByRole('button', { name: 'Request restore' }));
    await screen.findByText('Restore requested.');
    expect(app.calls.at(-1)?.body).toEqual({ username: 'dario2', current_password: 'mine' });
    expect(screen.queryByText(PASSWORD)).not.toBeInTheDocument();
    // The row now shows it, and only its author's action.
    const now = (await screen.findByText('Requested by Alice Rossi')).closest('tr')!;
    expect(
      within(now).getByRole('button', { name: 'Withdraw the request to restore Dario Verdi' }),
    ).toBeInTheDocument();
    expect(within(now).queryByRole('button', { name: /Request the restore/ })).toBeNull();
    expect(within(now).queryByRole('button', { name: /Approve/ })).toBeNull();
  });

  it('withdraws one’s own request', async () => {
    const app = open(ALL_PERMISSIONS, { ...entry, restore_request: asked });
    const row = await openTab(app);
    await app.user.click(within(row).getByRole('button', { name: /^Withdraw the request/ }));
    await screen.findByText('Request withdrawn.');
    expect(app.calls.at(-1)).toMatchObject({ method: 'DELETE', path: 'restore-request' });
    expect(
      await screen.findByRole('button', { name: 'Request the restore of Dario Verdi' }),
    ).toBeInTheDocument();
  });

  it('says that nobody else can approve', async () => {
    const app = open(ALL_PERMISSIONS, {
      ...entry,
      restore_request: asked,
      second_approver_available: false,
    });
    const row = await openTab(app);
    expect(within(row).getByText(/Nobody else can approve/)).toBeInTheDocument();
    expect(within(row).queryByRole('button', { name: /Approve/ })).not.toBeInTheDocument();
  });

  it('approves the request of somebody else and shows the password once', async () => {
    const app = open(ALL_PERMISSIONS, { ...entry, restore_request: theirs });
    const row = await openTab(app);
    expect(within(row).queryByRole('button', { name: /Withdraw/ })).not.toBeInTheDocument();
    await app.user.pointer({ keys: '[MouseRight]', target: row });
    expect(menuLabels()).toEqual(['Show items', 'Approve', 'Reject', 'Delete now']);
    await app.user.click(screen.getByRole('menuitem', { name: 'Approve' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(/Alice Rossi asked for it/)).toBeInTheDocument();
    expect(dialog.getByText('Username: dario. Role: Analista.')).toBeInTheDocument();
    const confirm = dialog.getByRole('button', { name: 'Approve and restore' });
    expect(confirm).toBeDisabled();
    await app.user.type(dialog.getByLabelText(/password/i, { selector: 'input' }), 'mine');
    await app.user.click(confirm);
    const shown = within(
      await screen.findByRole('dialog', { name: 'New temporary password of Dario Verdi' }),
    );
    expect(app.calls.at(-1)).toEqual({
      method: 'POST',
      path: 'approve',
      body: { request_id: 'r1', current_password: 'mine' },
    });
    expect(shown.getByText(PASSWORD)).toBeInTheDocument();
    expect(shown.getByText(/shown only once/)).toBeInTheDocument();
    expect(shown.getByRole('button', { name: 'Copy password' })).toBeInTheDocument();
    await app.user.click(shown.getByRole('checkbox'));
    await app.user.click(shown.getByRole('button', { name: 'Done' }));
    expect(screen.queryByText(PASSWORD)).not.toBeInTheDocument();
    await screen.findByText('No deleted user has retained material.');
  });

  it('explains a request that is void, without a password', async () => {
    const app = open(
      ALL_PERMISSIONS,
      { ...entry, restore_request: theirs },
      'restore_request_void',
    );
    const row = await openTab(app);
    await app.user.click(
      within(row).getByRole('button', { name: 'Approve the restore of Dario Verdi' }),
    );
    const dialog = within(await screen.findByRole('dialog'));
    await app.user.type(dialog.getByLabelText(/password/i, { selector: 'input' }), 'mine');
    await app.user.click(dialog.getByRole('button', { name: 'Approve and restore' }));
    expect(await dialog.findByText(/The request is no longer valid/)).toBeInTheDocument();
    expect(screen.queryByText(PASSWORD)).not.toBeInTheDocument();
  });

  it('rejects with an optional reason, which is shown afterwards', async () => {
    const app = open(ALL_PERMISSIONS, { ...entry, restore_request: theirs });
    const row = await openTab(app);
    await app.user.click(
      within(row).getByRole('button', { name: 'Reject the restore of Dario Verdi' }),
    );
    const dialog = within(await screen.findByRole('dialog'));
    await app.user.type(dialog.getByLabelText('Reason (optional)'), 'Not needed');
    await app.user.type(dialog.getByLabelText(/password/i, { selector: 'input' }), 'mine');
    await app.user.click(dialog.getByRole('button', { name: 'Reject' }));
    await screen.findByText('Request rejected.');
    expect(app.calls.at(-1)?.body).toEqual({
      request_id: 'r1',
      current_password: 'mine',
      reason: 'Not needed',
    });
    expect(await screen.findByText('Rejected by Bruno Neri')).toBeInTheDocument();
    expect(screen.getByText('Not needed')).toBeInTheDocument();
  });

  it('restores at once where one person is enough', async () => {
    const app = open(ALL_PERMISSIONS, { ...entry, restore_needs_approval: false }, null);
    const row = await openTab(app);
    await app.user.click(
      within(row).getByRole('button', { name: 'Restore the account of Dario Verdi' }),
    );
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.queryByText(/must approve/)).not.toBeInTheDocument();
    await app.user.type(dialog.getByLabelText(/current password/, { selector: 'input' }), 'mine');
    await app.user.click(dialog.getByRole('button', { name: 'Restore account' }));
    expect(await screen.findByText(PASSWORD)).toBeInTheDocument();
  });

  it('opens on this tab from a notification', async () => {
    open(ALL_PERMISSIONS, entry, null, '/team?tab=deleted');
    expect(await screen.findByRole('tab', { name: TAB })).toHaveAttribute('aria-selected', 'true');
  });

  it('purges now with the confirmation of the caller', async () => {
    const app = open();
    const row = await openTab(app);
    await app.user.click(
      within(row).getByRole('button', { name: 'Delete the material of Dario Verdi now' }),
    );
    const dialog = await screen.findByRole('dialog');
    expect(dialog.querySelector('[data-hazard]')).not.toBeNull();
    const confirm = within(dialog).getByRole('button', { name: 'Delete now' });
    expect(confirm).toBeDisabled();
    await app.user.type(within(dialog).getByLabelText(/password/i, { selector: 'input' }), 'mine');
    await app.user.click(confirm);
    await screen.findByText('No deleted user has retained material.');
    expect(app.calls.at(-1)?.body).toEqual({ current_password: 'mine' });
  });

  it('shows nothing to do for a user the caller could not restore', async () => {
    const app = open(ALL_PERMISSIONS, {
      ...entry,
      item_count: null,
      total_bytes: null,
      second_approver_available: null,
    });
    const row = await openTab(app);
    expect(within(row).getAllByText('—')).toHaveLength(4);
    expect(within(row).queryByRole('button')).not.toBeInTheDocument();
    await app.user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
});
