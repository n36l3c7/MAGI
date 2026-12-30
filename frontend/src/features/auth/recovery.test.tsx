import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse, type JsonBodyType } from 'msw';
import { beforeEach, describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const CONFIRMATION = /If that account exists and has an e-mail address/;
const PASSWORD = 'a long enough passphrase';
const API = '/api/v1/auth';

async function ask(answer: () => Response) {
  server.use(http.post(`${API}/recovery`, answer));
  const app = renderApp('/login');
  await app.user.click(await screen.findByRole('link', { name: 'Forgot your password?' }));
  await app.user.type(await screen.findByLabelText('Username'), 'alice');
  await app.user.click(screen.getByRole('button', { name: 'Send the link' }));
  return app;
}

describe('asking for a recovery link', () => {
  beforeEach(() => {
    mockAuthServer();
  });

  it.each<[string, () => Response]>([
    ['accepted', () => HttpResponse.json({ accepted: true }, { status: 202 })],
    ['another body', () => HttpResponse.json({ accepted: false }, { status: 202 })],
    ['unknown account', () => HttpResponse.json(errorBody('not_found'), { status: 404 })],
    ['server error', () => HttpResponse.json(errorBody('boom'), { status: 500 })],
    ['network error', () => HttpResponse.error()],
  ])('says the same thing: %s', async (_name, answer) => {
    await ask(answer);
    const message = await screen.findByText(CONFIRMATION);
    await waitFor(() => expect(message).toHaveFocus());
  });

  it('says to wait on 429, with the time', async () => {
    await ask(() =>
      HttpResponse.json(errorBody('too_many_requests'), {
        status: 429,
        headers: { 'Retry-After': '600' },
      }),
    );
    expect(await screen.findByRole('alert')).toHaveTextContent('about 10 minutes');
    expect(screen.queryByText(CONFIRMATION)).not.toBeInTheDocument();
  });

  it('asks for the username', async () => {
    const { user } = renderApp('/recover-request');
    await user.click(await screen.findByRole('button', { name: 'Send the link' }));
    expect(screen.getByText('Enter the username.')).toBeInTheDocument();
  });
});

function open(token = 'secret-token') {
  window.history.replaceState(null, '', `/recover#token=${token}`);
  return renderApp(`/recover#token=${token}`);
}

const valid = () =>
  server.use(http.post(`${API}/recovery/check`, () => HttpResponse.json({ valid: true })));

const complete = (status: number, body: JsonBodyType = null, seen: unknown[] = []) =>
  server.use(
    http.post(`${API}/recovery/complete`, async ({ request }) => {
      seen.push(await request.json());
      return status === 204
        ? new HttpResponse(null, { status })
        : HttpResponse.json(body, { status });
    }),
  );

async function submit(user: ReturnType<typeof renderApp>['user']) {
  await user.type(await screen.findByLabelText('New password'), PASSWORD);
  await user.type(screen.getByLabelText('Confirm new password'), PASSWORD);
  await user.click(screen.getByRole('button', { name: 'Change password' }));
}

describe('the recovery page', () => {
  beforeEach(() => {
    mockAuthServer();
    window.localStorage.clear();
  });

  it('removes the token from the address and sends it in the body only', async () => {
    const seen: unknown[] = [];
    server.use(
      http.post(`${API}/recovery/check`, async ({ request }) => {
        seen.push(await request.json());
        return HttpResponse.json({ valid: true });
      }),
    );
    open();
    expect(await screen.findByLabelText('New password')).toBeInTheDocument();
    expect(window.location.hash).toBe('');
    expect(window.location.pathname).toBe('/recover');
    expect(seen).toContainEqual({ token: 'secret-token' });
    expect(screen.queryByLabelText('Current password')).not.toBeInTheDocument();
    expect(JSON.stringify({ ...window.localStorage, ...window.sessionStorage })).not.toContain(
      'secret-token',
    );
  });

  it('is a dead end for a link that does not work', async () => {
    server.use(
      http.post(`${API}/recovery/check`, () =>
        HttpResponse.json(errorBody('recovery_invalid'), { status: 400 }),
      ),
    );
    const { user, router } = open();
    expect(await screen.findByRole('alert')).toHaveTextContent('not valid any more');
    expect(screen.queryByLabelText('New password')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Ask for a new link' }));
    expect(router.state.location.pathname).toBe('/recover-request');
  });

  it('is a dead end without a token', async () => {
    renderApp('/recover');
    expect(await screen.findByRole('alert')).toHaveTextContent('not valid any more');
  });

  it('shows the dead end when the link expires before the submit', async () => {
    valid();
    complete(400, errorBody('recovery_invalid'));
    const { user } = open();
    await submit(user);
    expect(await screen.findByRole('alert')).toHaveTextContent('not valid any more');
  });

  it('keeps the form on a refused password', async () => {
    valid();
    complete(400, errorBody('password_policy'));
    const { user } = open();
    await submit(user);
    expect(
      await screen.findByText('The new password does not meet the requirements.'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('New password')).toBeInTheDocument();
  });

  it('sets the password and leads to the sign-in page', async () => {
    valid();
    const seen: unknown[] = [];
    complete(204, null, seen);
    const { user, router } = open();
    await submit(user);
    expect(await screen.findByText(/All sessions and API keys/)).toHaveTextContent('second factor');
    expect(seen).toEqual([{ token: 'secret-token', new_password: PASSWORD }]);
    await user.click(screen.getByRole('button', { name: 'Back to sign-in' }));
    expect(router.state.location.pathname).toBe('/login');
  });
});

describe('guards', () => {
  it.each(['/recover-request', '/recover'])('opens %s on a first run too', async (path) => {
    mockAuthServer().bootstrapNeeded = true;
    const { router } = renderApp(path);
    expect(await screen.findByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(path);
  });

  it.each(['/recover-request', '/recover#token=x'])(
    'sends a signed-in user away from %s',
    async (path) => {
      mockAuthServer(makeMe());
      const { router } = renderApp(path);
      await waitFor(() => expect(router.state.location.pathname).not.toMatch(/recover/));
    },
  );
});

describe('one’s own e-mail address', () => {
  async function change(address: string, password: string) {
    const app = renderApp('/account');
    const field = await screen.findByLabelText('New e-mail address');
    await app.user.clear(field);
    await app.user.type(field, address);
    if (password) await app.user.type(screen.getByLabelText('Password for this change'), password);
    await app.user.click(screen.getByRole('button', { name: 'Change address' }));
    return app;
  }

  function patched(status = 200, code = '') {
    const seen: unknown[] = [];
    mockAuthServer(makeMe());
    server.use(
      http.patch(`${API}/me`, async ({ request }) => {
        seen.push(await request.json());
        return HttpResponse.json(status === 200 ? makeMe().user : errorBody(code), { status });
      }),
    );
    return seen;
  }

  it('needs the password', async () => {
    const seen = patched();
    await change('new@example.org', '');
    expect(screen.getByText('Enter the password.')).toBeInTheDocument();
    expect(seen).toHaveLength(0);
  });

  it('sends the address with the password', async () => {
    const seen = patched();
    await change('new@example.org', 'secret');
    expect(await screen.findByText('E-mail address changed.')).toBeInTheDocument();
    expect(seen).toEqual([{ email: 'new@example.org', current_password: 'secret' }]);
  });

  it('shows a wrong password', async () => {
    patched(400, 'invalid_password');
    await change('new@example.org', 'wrong');
    expect(await screen.findByText('The current password is wrong.')).toBeInTheDocument();
  });
});
