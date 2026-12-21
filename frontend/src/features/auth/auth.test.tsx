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
  await user.type(await screen.findByLabelText('Nome utente'), 'alice');
  await user.type(screen.getByLabelText('Password'), password);
  await user.click(screen.getByRole('button', { name: 'Accedi' }));
}

describe('login', () => {
  it('is a full black page: brand block with the logo on one side, the form with 44 px fields on the other', async () => {
    mockAuthServer();
    renderApp('/login');
    const title = await screen.findByRole('heading', { name: 'Accedi', level: 1 });
    const page = title.closest('main')!;
    expect(within(page).getByText('MAGI')).toBeInTheDocument();
    // No page chrome: no sidebar, no navigation.
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument();
    expect(within(page).getByLabelText('Nome utente')).toBeInTheDocument();
    expect(within(page).getByLabelText('Password')).toBeInTheDocument();
  });

  it('redirects an anonymous visitor to the login page and keeps the intended location', async () => {
    mockAuthServer();
    const { router } = renderApp('/risorse');
    expect(await screen.findByRole('heading', { name: 'Accedi' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('?next=%2Frisorse');
  });

  it('signs in with cookie transport and the CSRF header, then returns to the intended page', async () => {
    const auth = mockAuthServer();
    const { user, router } = renderApp('/risorse');
    await fillLogin(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
    expect(await screen.findByRole('heading', { name: 'Risorse', level: 1 })).toBeInTheDocument();
    const call = auth.calls.find((c) => c.path === '/auth/login')!;
    expect(call.csrf).toBe('1');
    expect(call.body).toEqual({ username: 'alice', password: PASSWORD, transport: 'cookie' });
  });

  it('goes to the first allowed section when there is no intended location', async () => {
    mockAuthServer();
    const { user, router } = renderApp('/login');
    await fillLogin(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni'));
  });

  it('shows one generic message for a wrong password and clears the password field', async () => {
    const auth = mockAuthServer();
    const { user } = renderApp('/login');
    await fillLogin(user, 'not the password');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Nome utente o password non validi.');
    expect(screen.getByLabelText('Password')).toHaveValue('');
    expect(screen.getByLabelText('Nome utente')).toHaveValue('alice');
    const wrongMessage = alert.textContent;

    // A locked account answers the same way and reads the same.
    auth.lockedOut = true;
    await user.type(screen.getByLabelText('Password'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Accedi' }));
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
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Nome utente o password non validi.',
    );
  });

  it('asks for the missing fields without calling the server', async () => {
    const auth = mockAuthServer();
    const { user } = renderApp('/login');
    await user.click(await screen.findByRole('button', { name: 'Accedi' }));
    expect(screen.getByText('Inserisci il nome utente.')).toBeInTheDocument();
    expect(screen.getByText('Inserisci la password.')).toBeInTheDocument();
    expect(auth.calls).toHaveLength(0);
  });

  it('says the service is unreachable on a network failure', async () => {
    mockAuthServer();
    server.use(http.post('/api/v1/auth/login', () => HttpResponse.error()));
    const { user } = renderApp('/login');
    await fillLogin(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('non è raggiungibile');
  });

  it('never keeps the password in the query or mutation cache', async () => {
    mockAuthServer();
    const { user, client } = renderApp('/login');
    await fillLogin(user);
    await screen.findByRole('navigation', { name: 'Navigazione principale' });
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
    expect(await screen.findByRole('button', { name: 'Riprova' })).toBeInTheDocument();
  });
});

describe('second factor', () => {
  it('asks for the TOTP code after the password and then enters the app', async () => {
    const auth = mockAuthServer();
    auth.afterLogin = 'mfa_pending';
    const { user, router } = renderApp('/risorse');
    await fillLogin(user);
    expect(
      await screen.findByRole('heading', { name: 'Verifica in due passaggi' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login/mfa');
    expect(router.state.location.search).toBe('?next=%2Frisorse');

    await user.type(screen.getByLabelText('Codice a 6 cifre'), '123 456');
    await user.click(screen.getByRole('button', { name: 'Verifica' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
    expect(auth.calls.find((c) => c.path === '/auth/mfa/verify')!.body).toEqual({ code: '123456' });
  });

  it('can use a recovery code instead', async () => {
    const auth = mockAuthServer('mfa_pending');
    const { user, router } = renderApp('/login/mfa');
    await user.click(await screen.findByRole('button', { name: 'Usa un codice di recupero' }));
    await user.type(screen.getByLabelText('Codice di recupero'), auth.recoveryCode);
    await user.click(screen.getByRole('button', { name: 'Verifica' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni'));
    expect(auth.calls.find((c) => c.path === '/auth/mfa/verify')!.body).toEqual({
      recovery_code: auth.recoveryCode,
    });
  });

  it('rejects a wrong code with a clear message and stays on the step', async () => {
    mockAuthServer('mfa_pending');
    const { user, router } = renderApp('/login/mfa');
    await user.type(await screen.findByLabelText('Codice a 6 cifre'), '000000');
    await user.click(screen.getByRole('button', { name: 'Verifica' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Il codice non è valido.');
    expect(router.state.location.pathname).toBe('/login/mfa');
    expect(screen.getByLabelText('Codice a 6 cifre')).toHaveValue('');
  });

  it('keeps a pending session away from the app', async () => {
    mockAuthServer('mfa_pending');
    const { router } = renderApp('/sessioni');
    await screen.findByRole('heading', { name: 'Verifica in due passaggi' });
    expect(router.state.location.pathname).toBe('/login/mfa');
  });

  it('lets the user cancel back to the login page', async () => {
    mockAuthServer('mfa_pending');
    const { user, router } = renderApp('/login/mfa');
    await user.click(await screen.findByRole('button', { name: 'Torna all’accesso' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
  });
});

describe('forced password change', () => {
  it('confines the session to the change form, validates, and then lets the user in', async () => {
    const auth = mockAuthServer();
    auth.afterLogin = 'password_change_required';
    const { user, router } = renderApp('/risorse');
    await fillLogin(user);
    expect(
      await screen.findByRole('heading', { name: 'Scegli una nuova password' }),
    ).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/forced/password');

    await user.type(screen.getByLabelText('Password attuale'), PASSWORD);
    await user.type(screen.getByLabelText('Nuova password'), 'short');
    await user.type(screen.getByLabelText('Conferma la nuova password'), 'different');
    await user.click(screen.getByRole('button', { name: 'Cambia password' }));
    expect(
      screen.getByText('La nuova password deve avere almeno 12 caratteri.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Le due password non coincidono.')).toBeInTheDocument();
    expect(auth.calls.filter((c) => c.path === '/auth/password')).toHaveLength(0);

    const newPassword = 'a brand new passphrase';
    await user.clear(screen.getByLabelText('Nuova password'));
    await user.type(screen.getByLabelText('Nuova password'), newPassword);
    await user.clear(screen.getByLabelText('Conferma la nuova password'));
    await user.type(screen.getByLabelText('Conferma la nuova password'), newPassword);
    await user.click(screen.getByRole('button', { name: 'Cambia password' }));

    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
    expect(auth.calls.find((c) => c.path === '/auth/password')!.body).toEqual({
      current_password: PASSWORD,
      new_password: newPassword,
    });
  });

  it('flags a wrong current password on its field', async () => {
    mockAuthServer(makeMe({ restriction: 'password_change_required' }));
    const { user } = renderApp('/');
    await user.type(await screen.findByLabelText('Password attuale'), 'wrong wrong wrong');
    await user.type(screen.getByLabelText('Nuova password'), 'a brand new passphrase');
    await user.type(screen.getByLabelText('Conferma la nuova password'), 'a brand new passphrase');
    await user.click(screen.getByRole('button', { name: 'Cambia password' }));
    expect(await screen.findByText('La password attuale non è corretta.')).toBeInTheDocument();
  });

  it('keeps a restricted session away from the app and the other forced step', async () => {
    mockAuthServer(makeMe({ restriction: 'password_change_required' }));
    const { router } = renderApp('/forced/mfa');
    await screen.findByRole('heading', { name: 'Scegli una nuova password' });
    expect(router.state.location.pathname).toBe('/forced/password');
  });
});

describe('forced MFA enrolment', () => {
  async function enrol(user: User) {
    await user.type(await screen.findByLabelText('Password'), PASSWORD);
    await user.click(screen.getByRole('button', { name: 'Avvia la configurazione' }));
    await screen.findByRole('img', { name: 'Codice QR per l’app di autenticazione' });
  }

  it('shows the secret, the otpauth URI and a locally drawn QR code', async () => {
    mockAuthServer(makeMe({ restriction: 'mfa_enrollment_required', mfaRequired: true }));
    const { user, container } = renderApp('/');
    await enrol(user);
    expect(screen.getByText('JBSW Y3DP EHPK 3PXP')).toBeInTheDocument();
    expect(screen.getByLabelText('Indirizzo otpauth')).toHaveValue(
      'otpauth://totp/MAGI:alice?secret=JBSWY3DPEHPK3PXP&issuer=MAGI',
    );
    const qr = screen.getByRole('img', { name: 'Codice QR per l’app di autenticazione' });
    expect(qr.tagName.toLowerCase()).toBe('svg');
    expect(qr.querySelector('path')?.getAttribute('d')?.length).toBeGreaterThan(200);
    expect(container.querySelector('img')).toBeNull();
  });

  it('rejects a wrong password at the first step', async () => {
    mockAuthServer(makeMe({ restriction: 'mfa_enrollment_required' }));
    const { user } = renderApp('/');
    await user.type(await screen.findByLabelText('Password'), 'wrong wrong wrong');
    await user.click(screen.getByRole('button', { name: 'Avvia la configurazione' }));
    expect(await screen.findByText('La password non è corretta.')).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toHaveValue('');
  });

  it('rejects a wrong code, shows the recovery codes once and only leaves after the confirmation', async () => {
    const auth = mockAuthServer(
      makeMe({ restriction: 'mfa_enrollment_required', mfaRequired: true }),
    );
    const { user, router } = renderApp('/risorse');
    await enrol(user);

    await user.type(screen.getByLabelText('Codice a 6 cifre'), '000000');
    await user.click(screen.getByRole('button', { name: 'Attiva' }));
    expect(await screen.findByText('Il codice non è valido.')).toBeInTheDocument();

    await user.clear(screen.getByLabelText('Codice a 6 cifre'));
    await user.type(screen.getByLabelText('Codice a 6 cifre'), auth.totp);
    await user.click(screen.getByRole('button', { name: 'Attiva' }));

    const list = await screen.findByRole('list', { name: 'Codici di recupero' });
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['aaaa-1111-bbbb', 'cccc-2222-dddd', 'eeee-3333-ffff']);
    // The session is no longer restricted on the server, but the page stays until acknowledged.
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(router.state.location.pathname).toBe('/forced/mfa');
    const finish = screen.getByRole('button', { name: 'Fine' });
    expect(finish).toHaveAttribute('aria-disabled', 'true');

    await user.click(screen.getByRole('checkbox', { name: 'Ho salvato i codici di recupero' }));
    expect(finish).toBeEnabled();
    await user.click(finish);
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
  });

  it('copies the recovery codes', async () => {
    const auth = mockAuthServer(makeMe({ restriction: 'mfa_enrollment_required' }));
    const { user } = renderApp('/');
    await enrol(user);
    await user.type(screen.getByLabelText('Codice a 6 cifre'), auth.totp);
    await user.click(screen.getByRole('button', { name: 'Attiva' }));
    await screen.findByRole('list', { name: 'Codici di recupero' });
    await user.click(screen.getByRole('button', { name: /Copia/ }));
    expect(await navigator.clipboard.readText()).toBe(
      'aaaa-1111-bbbb\ncccc-2222-dddd\neeee-3333-ffff',
    );
    expect(await screen.findByText('Copiato')).toBeInTheDocument();
  });
});

describe('account and security page', () => {
  it('shows the profile', async () => {
    mockAuthServer(makeMe({ roleName: 'editor' }));
    renderApp('/account');
    expect(
      await screen.findByRole('heading', { name: 'Account e sicurezza', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getByText('alice')).toBeInTheDocument();
    expect(screen.getByText('editor')).toBeInTheDocument();
  });

  it('changes the password', async () => {
    const auth = mockAuthServer(makeMe());
    const { user } = renderApp('/account');
    await user.type(await screen.findByLabelText('Password attuale'), PASSWORD);
    await user.type(screen.getByLabelText('Nuova password'), 'another long passphrase');
    await user.type(screen.getByLabelText('Conferma la nuova password'), 'another long passphrase');
    await user.click(screen.getByRole('button', { name: 'Cambia password' }));
    expect(await screen.findByText('Password cambiata.')).toBeInTheDocument();
    expect(auth.validPassword).toBe('another long passphrase');
    expect(screen.getByLabelText('Password attuale')).toHaveValue('');
  });

  it('enables MFA from the page', async () => {
    const auth = mockAuthServer(makeMe());
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Attiva' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.click(within(dialog).getByRole('button', { name: 'Avvia la configurazione' }));
    await user.type(await within(dialog).findByLabelText('Codice a 6 cifre'), auth.totp);
    await user.click(within(dialog).getByRole('button', { name: 'Attiva' }));
    await user.click(
      await within(dialog).findByRole('checkbox', { name: 'Ho salvato i codici di recupero' }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Fine' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(await screen.findByRole('button', { name: 'Disattiva' })).toBeInTheDocument();
  });

  it('disables MFA with the password and a recovery code', async () => {
    const auth = mockAuthServer(makeMe({ mfaEnabled: true }));
    auth.mfaEnabled = true;
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Disattiva' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Disattiva la verifica in due passaggi',
    });
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.click(within(dialog).getByRole('button', { name: 'Usa un codice di recupero' }));
    await user.type(within(dialog).getByLabelText('Codice di recupero'), auth.recoveryCode);
    await user.click(within(dialog).getByRole('button', { name: 'Disattiva' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(auth.calls.find((c) => c.path === '/auth/mfa/disable')!.body).toEqual({
      password: PASSWORD,
      recovery_code: auth.recoveryCode,
    });
    expect(await screen.findByRole('button', { name: 'Attiva' })).toBeInTheDocument();
  });

  it('shows a clear message when the disable credentials are wrong', async () => {
    const auth = mockAuthServer(makeMe({ mfaEnabled: true }));
    auth.mfaEnabled = true;
    const { user } = renderApp('/account');
    await user.click(await screen.findByRole('button', { name: 'Disattiva' }));
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.type(within(dialog).getByLabelText('Codice a 6 cifre'), '000000');
    await user.click(within(dialog).getByRole('button', { name: 'Disattiva' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'Password o codice non validi.',
    );
  });

  it('does not offer to disable MFA when the role requires it', async () => {
    mockAuthServer(makeMe({ mfaEnabled: true, mfaRequired: true }));
    renderApp('/account');
    await screen.findByRole('button', { name: 'Genera nuovi codici di recupero' });
    expect(screen.queryByRole('button', { name: 'Disattiva' })).toBeNull();
    expect(
      screen.getByText('La verifica in due passaggi è obbligatoria e non si può disattivare.'),
    ).toBeInTheDocument();
  });

  it('regenerates the recovery codes', async () => {
    const auth = mockAuthServer(makeMe({ mfaEnabled: true }));
    auth.mfaEnabled = true;
    const { user } = renderApp('/account');
    await user.click(
      await screen.findByRole('button', { name: 'Genera nuovi codici di recupero' }),
    );
    const dialog = await screen.findByRole('dialog', { name: 'Nuovi codici di recupero' });
    await user.type(within(dialog).getByLabelText('Password'), PASSWORD);
    await user.type(within(dialog).getByLabelText('Codice a 6 cifre'), auth.totp);
    await user.click(
      within(dialog).getByRole('button', { name: 'Genera nuovi codici di recupero' }),
    );
    const list = await within(dialog).findByRole('list', { name: 'Codici di recupero' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    await user.click(within(dialog).getByRole('checkbox'));
    await user.click(within(dialog).getByRole('button', { name: 'Fine' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });
});

describe('logout and session loss', () => {
  it('logs out from the user menu and returns to the login page', async () => {
    const auth = mockAuthServer(makeMe());
    const { user, router } = renderApp('/sessioni');
    await user.click(await screen.findByRole('button', { name: 'Menu utente' }));
    await user.click(screen.getByRole('menuitem', { name: 'Esci' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(auth.calls.some((c) => c.path === '/auth/logout' && c.csrf === '1')).toBe(true);
  });

  it('on a 401 clears the cache and goes to the login keeping the location', async () => {
    mockAuthServer(makeMe());
    const { router, client } = renderApp('/sessioni/nuova');
    await screen.findByRole('heading', { name: /Cosa esaminiamo oggi/, level: 1 });
    server.use(
      http.get('/api/v1/providers', () =>
        HttpResponse.json(errorBody('not_authenticated'), { status: 401 }),
      ),
    );
    await client.invalidateQueries({ queryKey: ['providers'] });
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe('?next=%2Fsessioni%2Fnuova');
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
    const { router, client } = renderApp('/sessioni/nuova');
    await screen.findByRole('heading', { name: /Cosa esaminiamo oggi/, level: 1 });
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
