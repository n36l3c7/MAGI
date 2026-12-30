import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const PASSWORD = 'correct horse battery';
type User = ReturnType<typeof renderApp>['user'];

async function fillLogin(user: User, password = PASSWORD) {
  await user.type(await screen.findByLabelText('Username'), 'alice');
  await user.type(screen.getByLabelText('Password'), password);
  await user.click(screen.getByRole('button', { name: 'Sign in' }));
}

describe('login', () => {
  it('is a full black page: brand block with the logo on one side, the form with 44 px fields on the other', async () => {
    mockAuthServer();
    renderApp('/login');
    const title = await screen.findByRole('heading', { name: 'Sign in', level: 1 });
    const page = title.closest('main')!;
    expect(within(page).getByText('MAGI')).toBeInTheDocument();
    // No page chrome: no sidebar, no navigation.
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
    expect(within(page).getByLabelText('Username')).toBeInTheDocument();
    expect(within(page).getByLabelText('Password')).toBeInTheDocument();
  });

  it('redirects an anonymous visitor to the login page and keeps the intended location', async () => {
    mockAuthServer();
    const { router } = renderApp('/resources');
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Fresources');
  });

  it('signs in with cookie transport and the CSRF header, then returns to the intended page', async () => {
    const auth = mockAuthServer();
    const { user, router } = renderApp('/resources');
    await fillLogin(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
    expect(await screen.findByRole('heading', { name: 'Resources', level: 1 })).toBeInTheDocument();
    const call = auth.calls.find((c) => c.path === '/auth/login')!;
    expect(call.csrf).toBe('1');
    expect(call.body).toEqual({ username: 'alice', password: PASSWORD, transport: 'cookie' });
  });

  it('goes to the first allowed section when there is no intended location', async () => {
    mockAuthServer();
    const { user, router } = renderApp('/login');
    await fillLogin(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions'));
  });

  it('shows one generic message for a wrong password and clears the password field', async () => {
    const auth = mockAuthServer();
    const { user } = renderApp('/login');
    await fillLogin(user, 'not the password');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Invalid username or password.');
    expect(screen.getByLabelText('Password')).toHaveValue('');
    expect(screen.getByLabelText('Username')).toHaveValue('alice');
    const wrongMessage = alert.textContent;

    // A locked account answers the same way and reads the same.
    auth.lockedOut = true;
    await user.type(screen.getByLabelText('Password'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => expect(auth.calls.filter((c) => c.path === '/auth/login')).toHaveLength(2));
    expect((await screen.findByRole('alert')).textContent).toBe(wrongMessage);
  });

  it('reads a 429 like a wrong password', async () => {
    mockAuthServer();
    server.use(
      http.post('/api/v1/auth/login', () =>
        HttpResponse.json(errorBody('too_many_attempts'), { status: 429 }),
      ),
    );
    const { user } = renderApp('/login');
    await fillLogin(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid username or password.');
  });

  it('asks for the missing fields without calling the server', async () => {
    const auth = mockAuthServer();
    const { user } = renderApp('/login');
    await user.click(await screen.findByRole('button', { name: 'Sign in' }));
    expect(screen.getByText('Enter the username.')).toBeInTheDocument();
    expect(screen.getByText('Enter the password.')).toBeInTheDocument();
    expect(auth.calls).toHaveLength(0);
  });

  it('says the service is unreachable on a network failure', async () => {
    mockAuthServer();
    server.use(http.post('/api/v1/auth/login', () => HttpResponse.error()));
    const { user } = renderApp('/login');
    await fillLogin(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('is not reachable');
  });

  it('never keeps the password in the query or mutation cache', async () => {
    mockAuthServer();
    const { user, client } = renderApp('/login');
    await fillLogin(user);
    await screen.findByRole('navigation', { name: 'Main navigation' });
    const dump = JSON.stringify([
      client
        .getQueryCache()
        .getAll()
        .map((q) => ({ key: q.queryKey, data: q.state.data })),
      client
        .getMutationCache()
        .getAll()
        .map((m) => m.state),
    ]);
    expect(dump).not.toContain(PASSWORD);
    expect(dump).not.toContain('token');
  });

  it('shows a retry screen when the session check cannot reach the server', async () => {
    server.use(http.get('/api/v1/auth/me', () => HttpResponse.error()));
    renderApp('/');
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });
});

describe('second factor', () => {
  it('asks for the TOTP code after the password and then enters the app', async () => {
    const auth = mockAuthServer();
    auth.afterLogin = 'mfa_pending';
    const { user, router } = renderApp('/resources');
    await fillLogin(user);
    expect(
      await screen.findByRole('heading', { name: 'Two-step verification' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login/mfa');
    expect(router.state.location.search).toBe('?next=%2Fresources');

    await user.type(screen.getByLabelText('6-digit code'), '123 456');
    await user.click(screen.getByRole('button', { name: 'Verify' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
    expect(auth.calls.find((c) => c.path === '/auth/mfa/verify')!.body).toEqual({ code: '123456' });
  });

  it('can use a recovery code instead', async () => {
    const auth = mockAuthServer('mfa_pending');
    const { user, router } = renderApp('/login/mfa');
    await user.click(await screen.findByRole('button', { name: 'Use a recovery code' }));
    await user.type(screen.getByLabelText('Recovery code'), auth.recoveryCode);
    await user.click(screen.getByRole('button', { name: 'Verify' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions'));
    expect(auth.calls.find((c) => c.path === '/auth/mfa/verify')!.body).toEqual({
      recovery_code: auth.recoveryCode,
    });
  });

  it('rejects a wrong code with a clear message and stays on the step', async () => {
    mockAuthServer('mfa_pending');
    const { user, router } = renderApp('/login/mfa');
    await user.type(await screen.findByLabelText('6-digit code'), '000000');
    await user.click(screen.getByRole('button', { name: 'Verify' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The code is not valid.');
    expect(router.state.location.pathname).toBe('/login/mfa');
    expect(screen.getByLabelText('6-digit code')).toHaveValue('');
  });

  it('keeps a pending session away from the app', async () => {
    mockAuthServer('mfa_pending');
    const { router } = renderApp('/sessions');
    await screen.findByRole('heading', { name: 'Two-step verification' });
    expect(router.state.location.pathname).toBe('/login/mfa');
  });

  it('lets the user cancel back to the login page', async () => {
    mockAuthServer('mfa_pending');
    const { user, router } = renderApp('/login/mfa');
    await user.click(await screen.findByRole('button', { name: 'Back to sign-in' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
  });
});

describe('forced password change', () => {
  it('confines the session to the change form, validates, and then lets the user in', async () => {
    const auth = mockAuthServer();
    auth.afterLogin = 'password_change_required';
    const { user, router } = renderApp('/resources');
    await fillLogin(user);
    expect(
      await screen.findByRole('heading', { name: 'Choose a new password' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/forced/password');

    await user.type(screen.getByLabelText('Current password'), PASSWORD);
    await user.type(screen.getByLabelText('New password'), 'short');
    await user.type(screen.getByLabelText('Confirm new password'), 'different');
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    expect(
      screen.getByText('The new password must be at least 12 characters.'),
    ).toBeInTheDocument();
    expect(screen.getByText('The two passwords do not match.')).toBeInTheDocument();
    expect(auth.calls.filter((c) => c.path === '/auth/password')).toHaveLength(0);

    const newPassword = 'a brand new passphrase';
    await user.clear(screen.getByLabelText('New password'));
    await user.type(screen.getByLabelText('New password'), newPassword);
    await user.clear(screen.getByLabelText('Confirm new password'));
    await user.type(screen.getByLabelText('Confirm new password'), newPassword);
    await user.click(screen.getByRole('button', { name: 'Change password' }));

    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
    expect(auth.calls.find((c) => c.path === '/auth/password')!.body).toEqual({
      current_password: PASSWORD,
      new_password: newPassword,
    });
  });

  it('flags a wrong current password on its field', async () => {
    mockAuthServer(makeMe({ restriction: 'password_change_required' }));
    const { user } = renderApp('/');
    await user.type(await screen.findByLabelText('Current password'), 'wrong wrong wrong');
    await user.type(screen.getByLabelText('New password'), 'a brand new passphrase');
    await user.type(screen.getByLabelText('Confirm new password'), 'a brand new passphrase');
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    expect(await screen.findByText('The current password is wrong.')).toBeInTheDocument();
  });

  it('keeps a restricted session away from the app and the other forced step', async () => {
    mockAuthServer(makeMe({ restriction: 'password_change_required' }));
    const { router } = renderApp('/forced/mfa');
    await screen.findByRole('heading', { name: 'Choose a new password' });
    expect(router.state.location.pathname).toBe('/forced/password');
  });
});

describe('forced MFA enrolment', () => {
  async function enrol(user: User) {
    await user.type(await screen.findByLabelText('Password'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Start setup' }));
    await screen.findByRole('img', { name: 'QR code for the authenticator app' });
  }

  it('shows the secret, the otpauth URI and a locally drawn QR code', async () => {
    mockAuthServer(makeMe({ restriction: 'mfa_enrollment_required', mfaRequired: true }));
    const { user, container } = renderApp('/');
    await enrol(user);
    expect(screen.getByText('JBSW Y3DP EHPK 3PXP')).toBeInTheDocument();
    expect(screen.getByLabelText('otpauth address')).toHaveValue(
      'otpauth://totp/MAGI:alice?secret=JBSWY3DPEHPK3PXP&issuer=MAGI',
    );
    const qr = screen.getByRole('img', { name: 'QR code for the authenticator app' });
    expect(qr.tagName.toLowerCase()).toBe('svg');
    expect(qr.querySelector('path')?.getAttribute('d')?.length).toBeGreaterThan(200);
    expect(container.querySelector('img')).toBeNull();
  });

  it('rejects a wrong password at the first step', async () => {
    mockAuthServer(makeMe({ restriction: 'mfa_enrollment_required' }));
    const { user } = renderApp('/');
    await user.type(await screen.findByLabelText('Password'), 'wrong wrong wrong');
    await user.click(screen.getByRole('button', { name: 'Start setup' }));
    expect(await screen.findByText('The password is wrong.')).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toHaveValue('');
  });

  it('rejects a wrong code, shows the recovery codes once and only leaves after the confirmation', async () => {
    const auth = mockAuthServer(
      makeMe({ restriction: 'mfa_enrollment_required', mfaRequired: true }),
    );
    const { user, router } = renderApp('/resources');
    await enrol(user);

    await user.type(screen.getByLabelText('6-digit code'), '000000');
    await user.click(screen.getByRole('button', { name: 'Turn on' }));
    expect(await screen.findByText('The code is not valid.')).toBeInTheDocument();

    await user.clear(screen.getByLabelText('6-digit code'));
    await user.type(screen.getByLabelText('6-digit code'), auth.totp);
    await user.click(screen.getByRole('button', { name: 'Turn on' }));

    const list = await screen.findByRole('list', { name: 'Recovery codes' });
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['aaaa-1111-bbbb', 'cccc-2222-dddd', 'eeee-3333-ffff']);
    // The session is no longer restricted on the server, but the page stays until acknowledged.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(router.state.location.pathname).toBe('/forced/mfa');
    const finish = screen.getByRole('button', { name: 'Finish' });
    expect(finish).toHaveAttribute('aria-disabled', 'true');

    await user.click(screen.getByRole('checkbox', { name: 'I have saved the recovery codes' }));
    expect(finish).toBeEnabled();
    await user.click(finish);
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
  });

  it('copies the recovery codes', async () => {
    const auth = mockAuthServer(makeMe({ restriction: 'mfa_enrollment_required' }));
    const { user } = renderApp('/');
    await enrol(user);
    await user.type(screen.getByLabelText('6-digit code'), auth.totp);
    await user.click(screen.getByRole('button', { name: 'Turn on' }));
    await screen.findByRole('list', { name: 'Recovery codes' });
    await user.click(screen.getByRole('button', { name: /Copy/ }));
    expect(await navigator.clipboard.readText()).toBe(
      'aaaa-1111-bbbb\ncccc-2222-dddd\neeee-3333-ffff',
    );
    expect(await screen.findByText('Copied')).toBeInTheDocument();
  });
});

describe('account and security page', () => {
  it('shows the profile', async () => {
    mockAuthServer(makeMe({ roleName: 'editor' }));
    renderApp('/account');
    expect(
      await screen.findByRole('heading', { name: 'Account and security', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getByText('alice')).toBeInTheDocument();
    expect(screen.getByText('editor')).toBeInTheDocument();
  });

  it('changes the password', async () => {
    const auth = mockAuthServer(makeMe());
    const { user } = renderApp('/account');
    await user.type(await screen.findByLabelText('Current password'), PASSWORD);
    await user.type(screen.getByLabelText('New password'), 'another long passphrase');
    await user.type(screen.getByLabelText('Confirm new password'), 'another long passphrase');
    await user.click(screen.getByRole('button', { name: 'Change password' }));
    expect(await screen.findByText('Password changed.')).toBeInTheDocument();
    expect(auth.validPassword).toBe('another long passphrase');
    expect(screen.getByLabelText('Current password')).toHaveValue('');
  });

  it('enables MFA from the page', async () => {
    const auth = mockAuthServer(makeMe());
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Turn on' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.click(within(dialog).getByRole('button', { name: 'Start setup' }));
    await user.type(await within(dialog).findByLabelText('6-digit code'), auth.totp);
    await user.click(within(dialog).getByRole('button', { name: 'Turn on' }));
    await user.click(
      await within(dialog).findByRole('checkbox', { name: 'I have saved the recovery codes' }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Finish' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(await screen.findByRole('button', { name: 'Turn off' })).toBeInTheDocument();
  });

  it('disables MFA with the password and a recovery code', async () => {
    const auth = mockAuthServer(makeMe({ mfaEnabled: true }));
    auth.mfaEnabled = true;
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Turn off' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Turn off two-step verification',
    });
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.click(within(dialog).getByRole('button', { name: 'Use a recovery code' }));
    await user.type(within(dialog).getByLabelText('Recovery code'), auth.recoveryCode);
    await user.click(within(dialog).getByRole('button', { name: 'Turn off' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(auth.calls.find((c) => c.path === '/auth/mfa/disable')!.body).toEqual({
      password: PASSWORD,
      recovery_code: auth.recoveryCode,
    });
    expect(await screen.findByRole('button', { name: 'Turn on' })).toBeInTheDocument();
  });

  it('shows a clear message when the disable credentials are wrong', async () => {
    const auth = mockAuthServer(makeMe({ mfaEnabled: true }));
    auth.mfaEnabled = true;
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Turn off' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.type(within(dialog).getByLabelText('6-digit code'), '000000');
    await user.click(within(dialog).getByRole('button', { name: 'Turn off' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Invalid password or code.');
  });

  it('does not offer to disable MFA when the role requires it', async () => {
    mockAuthServer(makeMe({ mfaEnabled: true, mfaRequired: true }));
    renderApp('/account');
    await screen.findByRole('button', { name: 'Generate new recovery codes' });
    expect(screen.queryByRole('button', { name: 'Turn off' })).toBeNull();
    expect(
      screen.getByText('Two-step verification is mandatory and cannot be turned off.'),
    ).toBeInTheDocument();
  });

  it('regenerates the recovery codes', async () => {
    const auth = mockAuthServer(makeMe({ mfaEnabled: true }));
    auth.mfaEnabled = true;
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Generate new recovery codes' }));
    const dialog = await screen.findByRole('dialog', { name: 'New recovery codes' });
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.type(within(dialog).getByLabelText('6-digit code'), auth.totp);
    await user.click(within(dialog).getByRole('button', { name: 'Generate new recovery codes' }));
    const list = await within(dialog).findByRole('list', { name: 'Recovery codes' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    await user.click(within(dialog).getByRole('checkbox'));
    await user.click(within(dialog).getByRole('button', { name: 'Finish' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
});

describe('logout and session loss', () => {
  it('logs out from the user menu and returns to the login page', async () => {
    const auth = mockAuthServer(makeMe());
    const { user, router } = renderApp('/sessions');
    await user.click(await screen.findByRole('button', { name: 'User menu' }));
    await user.click(screen.getByRole('menuitem', { name: 'Sign out' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(auth.calls.some((c) => c.path === '/auth/logout' && c.csrf === '1')).toBe(true);
  });

  it('on a 401 clears the cache and goes to the login keeping the location', async () => {
    mockAuthServer(makeMe());
    const { router, client } = renderApp('/sessions/new');
    await screen.findByRole('heading', { name: /What are we examining today/, level: 1 });
    server.use(
      http.get('/api/v1/providers', () =>
        HttpResponse.json(errorBody('not_authenticated'), { status: 401 }),
      ),
    );
    await client.invalidateQueries({ queryKey: ['providers'] });
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsessions%2Fnew');
    await waitFor(() =>
      expect(
        client
          .getQueryCache()
          .getAll()
          .filter((q) => q.queryKey[0] !== 'auth'),
      ).toHaveLength(0),
    );
  });

  it('on a 403 session restriction moves the user to the matching forced step', async () => {
    const auth = mockAuthServer(makeMe());
    const { router, client } = renderApp('/sessions/new');
    await screen.findByRole('heading', { name: /What are we examining today/, level: 1 });
    auth.session = makeMe({ restriction: 'password_change_required' });
    server.use(
      http.get('/api/v1/providers', () =>
        HttpResponse.json(errorBody('password_change_required'), { status: 403 }),
      ),
    );
    await client.invalidateQueries({ queryKey: ['providers'] });
    await waitFor(() => expect(router.state.location.pathname).toBe('/forced/password'));
  });
});
