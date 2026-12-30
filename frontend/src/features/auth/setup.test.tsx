import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const PASSWORD = 'a long enough passphrase';
type User = ReturnType<typeof renderApp>['user'];
type Auth = ReturnType<typeof mockAuthServer>;

function firstRun(): Auth {
  const auth = mockAuthServer();
  auth.bootstrapNeeded = true;
  return auth;
}

const posted = (auth: Auth) => auth.calls.filter((c) => c.path === '/auth/bootstrap');

async function fill(user: User, password = PASSWORD, confirm = password) {
  await user.type(await screen.findByLabelText('Username'), ' root ');
  await user.type(screen.getByLabelText('Display name'), 'Ada Root');
  await user.type(screen.getByLabelText('Password'), password);
  await user.type(screen.getByLabelText('Repeat password'), confirm);
  await user.click(screen.getByRole('button', { name: 'Create administrator' }));
}

describe('first run', () => {
  it.each(['/', '/login', '/resources'])(
    'sends an anonymous visitor from %s to the setup page',
    async (from) => {
      const auth = firstRun();
      const { router } = renderApp(from);
      expect(
        await screen.findByRole('heading', { name: 'First start', level: 1 }),
      ).toBeInTheDocument();
      expect(router.state.location.pathname).toBe('/setup');
      expect(auth.bootstrapChecks).toBe(1);
    },
  );

  it('shows the login and closes /setup once an account exists', async () => {
    mockAuthServer();
    const { router } = renderApp('/setup');
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
  });

  it('does not block sign-in when the check fails', async () => {
    mockAuthServer();
    server.use(http.get('/api/v1/auth/bootstrap', () => HttpResponse.error()));
    const { router } = renderApp('/login');
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/login');
  });

  it('checks the fields before calling the server and focuses the first invalid one', async () => {
    const auth = firstRun();
    const { user } = renderApp('/setup');
    await user.click(await screen.findByRole('button', { name: 'Create administrator' }));
    expect(screen.getByText('Enter the username.')).toBeInTheDocument();
    expect(screen.getByText('Enter the display name.')).toBeInTheDocument();
    expect(screen.getByLabelText('Username')).toHaveFocus();

    await fill(user, 'short', 'other');
    expect(screen.getByText('The password must be at least 12 characters.')).toBeInTheDocument();
    expect(screen.getByText('The two passwords do not match.')).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toHaveFocus();
    expect(posted(auth)).toHaveLength(0);
  });

  it('creates the administrator and lands on the login with the username filled in', async () => {
    const auth = firstRun();
    const { user, router, client } = renderApp('/setup');
    await fill(user);
    expect(await screen.findByText('Account created. You can now sign in.')).toHaveAttribute(
      'role',
      'status',
    );
    expect(router.state.location.pathname).toBe('/login');
    expect(router.state.location.search).toBe('');
    expect(screen.getByLabelText('Username')).toHaveValue('root');
    expect(posted(auth)).toHaveLength(1);
    expect(posted(auth)[0]!.csrf).toBe('1');
    expect(posted(auth)[0]!.body).toEqual({
      username: 'root',
      display_name: 'Ada Root',
      password: PASSWORD,
    });
    expect(
      JSON.stringify(
        client
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain(PASSWORD);
  });

  it('goes to the login and warns when somebody else was first', async () => {
    const auth = firstRun();
    const { user, router } = renderApp('/setup');
    await screen.findByLabelText('Username');
    auth.bootstrapNeeded = false;
    await fill(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByText(/Account created/)).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent(
      'MAGI already has an administrator. If you did not create it, do not use this instance',
    );
  });

  it('shows what the server says when the host name is not allowed', async () => {
    firstRun();
    const message = 'Open MAGI by IP address or as localhost.';
    server.use(
      http.post('/api/v1/auth/bootstrap', () =>
        HttpResponse.json(errorBody('host_not_allowed', message), { status: 403 }),
      ),
    );
    const { user, router } = renderApp('/setup');
    await fill(user);
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(router.state.location.pathname).toBe('/setup');
  });

  it('does not warn on an ordinary visit to the login', async () => {
    mockAuthServer();
    renderApp('/login');
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows the password policy error of the server', async () => {
    firstRun();
    server.use(
      http.post('/api/v1/auth/bootstrap', () =>
        HttpResponse.json(errorBody('password_policy'), { status: 400 }),
      ),
    );
    const { user, router } = renderApp('/setup');
    await fill(user);
    expect(
      await screen.findByText('The password does not meet the requirements.'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Password')).toHaveFocus();
    expect(router.state.location.pathname).toBe('/setup');
  });

  it('shows any other server failure in the form', async () => {
    firstRun();
    server.use(http.post('/api/v1/auth/bootstrap', () => HttpResponse.error()));
    const { user } = renderApp('/setup');
    await fill(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('The server is not answering.');
  });

  it.each(['/login', '/setup', '/sessions'])('never asks a signed-in user at %s', async (from) => {
    const auth = mockAuthServer(makeMe());
    auth.bootstrapNeeded = true;
    const { router } = renderApp(from);
    await screen.findByRole('navigation', { name: 'Main navigation' });
    expect(router.state.location.pathname).toBe('/sessions');
    expect(auth.bootstrapChecks).toBe(0);
  });
});
