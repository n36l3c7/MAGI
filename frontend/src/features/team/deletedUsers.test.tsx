import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, makeRole, makeUser, page } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const TAB = 'Utenti eliminati';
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
};

function open(permissions: string[] = ALL_PERMISSIONS, first: object = entry) {
  mockAuthServer(makeMe({ permissions }));
  const calls: { method: string; path: string; body: unknown }[] = [];
  let entries = [first];
  let restoreError: string | null = 'username_taken';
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
      if (restoreError) {
        const code = restoreError;
        restoreError = null;
        return HttpResponse.json(errorBody(code), { status: 409 });
      }
      entries = [];
      return HttpResponse.json(makeUser());
    }),
    http.delete(`${BASE}/users/deletions/u-gone`, async ({ request }) => {
      calls.push({ method: 'DELETE', path: 'purge', body: await request.json() });
      entries = [];
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return { ...renderApp('/team'), calls };
}

const openTab = async (app: ReturnType<typeof open>) => {
  await app.user.click(await screen.findByRole('tab', { name: TAB }));
  return (await screen.findByText('Dario Verdi')).closest('tr')!;
};

describe('Team: deleted users', () => {
  it('has no tab without users.manage', async () => {
    open(['audit.read', 'users.delete']);
    await screen.findByRole('tab', { name: 'Registro attività' });
    expect(screen.queryByRole('tab', { name: TAB })).not.toBeInTheDocument();
  });

  it('lists the kept items as metadata only, asked once', async () => {
    const app = open();
    const row = await openTab(app);
    expect(within(row).getByText('da Alice Rossi')).toBeInTheDocument();
    // The size is there before anything is expanded.
    expect(within(row).getByRole('cell', { name: '2' })).toBeInTheDocument();
    expect(within(row).getByText(/KB|kB|KiB/)).toBeInTheDocument();
    expect(app.calls).toHaveLength(0);
    await app.user.click(
      within(row).getByRole('button', { name: 'Mostra elementi di Dario Verdi' }),
    );
    const kept = await screen.findByRole('table', { name: 'Elementi conservati di Dario Verdi' });
    expect(within(kept).getByText('Note private')).toBeInTheDocument();
    expect(within(kept).getByText('Modello')).toBeInTheDocument();
    expect(within(kept).queryByRole('link')).not.toBeInTheDocument();
    expect(app.calls).toHaveLength(1);
  });

  it('restores from the context menu, after a taken name is changed', async () => {
    const app = open();
    const row = await openTab(app);
    await app.user.pointer({ keys: '[MouseRight]', target: row });
    expect(
      within(screen.getByRole('menu'))
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Mostra elementi', 'Ripristina account', 'Elimina subito']);
    await app.user.click(screen.getByRole('menuitem', { name: 'Ripristina account' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(/Non tornano: secondo fattore/)).toBeInTheDocument();
    const password = dialog.getByLabelText<HTMLInputElement>('Password temporanea').value;
    const confirm = dialog.getByRole('button', { name: 'Ripristina account' });
    expect(confirm).toBeDisabled();
    const mine = () => dialog.getByLabelText(/La tua password attuale/, { selector: 'input' });
    await app.user.type(mine(), 'mine');
    await app.user.click(confirm);
    await dialog.findByRole('alert');
    expect(app.calls.at(-1)?.body).toEqual({ password, current_password: 'mine' });
    await app.user.type(mine(), 'mine');
    await app.user.type(dialog.getByLabelText('Nome utente'), '2');
    await app.user.click(dialog.getByRole('button', { name: 'Ripristina account' }));
    await waitFor(() =>
      expect(app.calls.at(-1)?.body).toEqual({
        password,
        username: 'dario2',
        current_password: 'mine',
      }),
    );
  });

  it('purges now with the confirmation of the caller', async () => {
    const app = open();
    const row = await openTab(app);
    await app.user.click(
      within(row).getByRole('button', { name: 'Elimina subito il materiale di Dario Verdi' }),
    );
    const dialog = await screen.findByRole('dialog');
    expect(dialog.querySelector('[data-hazard]')).not.toBeNull();
    const confirm = within(dialog).getByRole('button', { name: 'Elimina subito' });
    expect(confirm).toBeDisabled();
    await app.user.type(within(dialog).getByLabelText(/password/i, { selector: 'input' }), 'mine');
    await app.user.click(confirm);
    await screen.findByText('Nessun utente eliminato ha materiale conservato.');
    expect(app.calls.at(-1)?.body).toEqual({ current_password: 'mine' });
  });

  it('shows nothing to do for a user the caller could not restore', async () => {
    const app = open(ALL_PERMISSIONS, { ...entry, item_count: null, total_bytes: null });
    const row = await openTab(app);
    expect(within(row).getAllByText('—')).toHaveLength(3);
    expect(within(row).queryByRole('button')).not.toBeInTheDocument();
    await app.user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
});
