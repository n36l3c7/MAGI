import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';
import type { MailSettings } from '../../api/mail';
import { mailSettings } from '../../test/handlers';
import { renderWithProviders } from '../../test/render';
import { server } from '../../test/server';
import { MailCard } from './MailCard';

const URL = '/api/v1/settings/mail';

function mock(extra: Partial<MailSettings> = {}) {
  let state = { ...mailSettings, ...extra } as MailSettings;
  const calls: { method: string; body: unknown }[] = [];
  server.use(
    http.get(URL, () => HttpResponse.json(state)),
    http.patch(URL, async ({ request }) => {
      const body = (await request.json()) as Partial<MailSettings>;
      calls.push({ method: 'PATCH', body });
      state = { ...state, ...body };
      return HttpResponse.json(state);
    }),
    http.post(`${URL}/password/clear`, async ({ request }) => {
      calls.push({ method: 'POST', body: await request.json() });
      state = { ...state, has_password: false };
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return calls;
}

type User = ReturnType<typeof renderWithProviders>['user'];

/** The confirmation step: the caller's own password, then the action. */
async function confirm(user: User, button: string, secret = 'my-password') {
  const dialog = await screen.findByRole('dialog');
  await user.type(within(dialog).getByLabelText('Your MAGI password'), secret);
  await user.click(within(dialog).getByRole('button', { name: button }));
}

const render = () => {
  const onDirtyChange = vi.fn();
  return {
    ...renderWithProviders(<MailCard index={1} onDirtyChange={onDirtyChange} />),
    onDirtyChange,
  };
};
const stored = { host: 'smtp.example.org', from_address: 'magi@example.org', has_password: true };

describe('mail settings', () => {
  it('sends only what changed and reports unsaved changes', async () => {
    const calls = mock();
    const { user, onDirtyChange } = render();
    await user.type(await screen.findByLabelText('SMTP host'), 'smtp.example.org');
    expect(onDirtyChange).toHaveBeenLastCalledWith(true);
    await user.type(screen.getByLabelText('SMTP password'), 'hunter2');
    await user.click(screen.getByRole('button', { name: 'Save e-mail settings' }));
    await confirm(user, 'Confirm and save');
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]!.body).toEqual({
      host: 'smtp.example.org',
      password: 'hunter2',
      current_password: 'my-password',
    });
    await waitFor(() => expect(onDirtyChange).toHaveBeenLastCalledWith(false));
  });

  it('tells that no link can be mailed without the public address', async () => {
    mock({ public_url_set: false });
    render();
    expect(await screen.findByText(/MAGI_PUBLIC_URL is not set/)).toBeInTheDocument();
  });

  it('replaces and removes the stored password', async () => {
    const calls = mock(stored);
    const { user } = render();
    expect(await screen.findByText('A password is stored')).toBeInTheDocument();
    expect(screen.queryByLabelText('SMTP password')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Replace' }));
    await user.type(screen.getByLabelText('SMTP password'), 'new-secret');
    await user.click(screen.getByRole('button', { name: 'Save e-mail settings' }));
    await confirm(user, 'Confirm and save');
    await waitFor(() =>
      expect(calls[0]?.body).toEqual({ password: 'new-secret', current_password: 'my-password' }),
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: 'Remove' }));
    await confirm(user, 'Remove');
    await waitFor(() =>
      expect(calls).toContainEqual({
        method: 'POST',
        body: { current_password: 'my-password' },
      }),
    );
    await waitFor(() => expect(screen.queryByText('A password is stored')).not.toBeInTheDocument());
  });

  it('wants the password again for another server', async () => {
    const calls = mock(stored);
    const { user } = render();
    await user.type(await screen.findByLabelText('SMTP host'), 'x');
    await user.click(screen.getByRole('button', { name: 'Save e-mail settings' }));
    expect(screen.getByText('Enter the password again for another server.')).toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });

  it('lists the checks of a test with the server text as text', async () => {
    mock(stored);
    server.use(
      http.post(`${URL}/test`, () =>
        HttpResponse.json({
          ok: false,
          recovery_available: false,
          checks: [
            { name: 'connect', ok: true, error: null, reply: null },
            { name: 'auth', ok: false, error: 'auth_failed', reply: '535 <b>no</b>' },
          ],
        }),
      ),
    );
    const { user } = render();
    await user.type(await screen.findByLabelText('Send the test to'), 'a@example.org');
    await user.click(screen.getByRole('button', { name: 'Send a test e-mail' }));
    await confirm(user, 'Send a test e-mail');
    const list = await screen.findByRole('list', { name: 'Checks' });
    expect(list).toHaveTextContent('Connection OK');
    expect(list).toHaveTextContent('Username or password refused.');
    expect(within(list).getByText('535 <b>no</b>')).toBeInTheDocument();
  });

  it('saves the sender name without a confirmation', async () => {
    const calls = mock(stored);
    const { user } = render();
    await user.type(await screen.findByLabelText('Sender name'), ' Team');
    await user.click(screen.getByRole('button', { name: 'Save e-mail settings' }));
    await waitFor(() => expect(calls[0]?.body).toEqual({ from_name: 'MAGI Team' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('asks for the code when the server wants one, and explains a lack of permissions', async () => {
    mock(stored);
    let code = 'mfa_code_required';
    server.use(
      http.post(`${URL}/test`, () =>
        HttpResponse.json({ detail: { code, message: 'x' } }, { status: 403 }),
      ),
    );
    const { user } = render();
    await user.type(await screen.findByLabelText('Send the test to'), 'a@example.org');
    await user.click(screen.getByRole('button', { name: 'Send a test e-mail' }));
    await confirm(user, 'Send a test e-mail');
    const field = await screen.findByLabelText('Six-digit verification code');
    expect(screen.getByRole('alert')).toHaveTextContent('verification code is required');
    code = 'insufficient_privilege';
    await user.type(field, '123456');
    await user.click(
      within(screen.getByRole('dialog')).getByRole('button', { name: 'Send a test e-mail' }),
    );
    expect(await screen.findByText(/needs every permission/)).toBeInTheDocument();
  });

  it('says to wait when tests are too many', async () => {
    mock(stored);
    server.use(
      http.post(`${URL}/test`, () =>
        HttpResponse.json(
          { detail: { code: 'too_many_requests', message: 'x' } },
          { status: 429, headers: { 'Retry-After': '30' } },
        ),
      ),
    );
    const { user } = render();
    await user.type(await screen.findByLabelText('Send the test to'), 'a@example.org');
    await user.click(screen.getByRole('button', { name: 'Send a test e-mail' }));
    await confirm(user, 'Send a test e-mail');
    expect(await screen.findByRole('alert')).toHaveTextContent('30 seconds');
  });
});

describe('stored password menu', () => {
  it('offers replace and remove on right click', async () => {
    mock(stored);
    render();
    fireEvent.contextMenu(await screen.findByText('A password is stored'));
    await screen.findByRole('menu');
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Replace',
      'Remove',
    ]);
  });
});
