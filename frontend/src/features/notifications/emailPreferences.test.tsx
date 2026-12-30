import { screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { mockNotifications } from '../../test/wave12';

const API = '/api/v1';
const SWITCHES = {
  'session.invited': { email: false, email_available: true },
  'comment.reply': { email: false, email_available: false },
};

function setup({ enabled = true, email = 'alice@example.test' as string | null } = {}) {
  const me = makeMe();
  mockAuthServer({ ...me, user: { ...me.user, email } });
  const state = mockNotifications([]);
  const puts: unknown[] = [];
  server.use(
    http.get(`${API}/notifications/preferences/email`, () =>
      HttpResponse.json({ ...SWITCHES, mail_enabled: enabled }),
    ),
    http.put(`${API}/notifications/preferences/email`, async ({ request }) => {
      puts.push(await request.json());
      return HttpResponse.json({
        ...SWITCHES,
        'session.invited': { email: true, email_available: true },
      });
    }),
  );
  return { ...renderApp('/notifications'), state, puts };
}

const mailSwitch = () => screen.findByRole('switch', { name: /^E-mail: Session invitations/ });

describe('e-mail notification switches', () => {
  it('saves only the e-mail changes, and a dash for what cannot be mailed', async () => {
    const { user, puts, state } = setup();
    await user.click(await mailSwitch());
    expect(screen.getByText('Not sent by e-mail: Replies to your threads')).toBeInTheDocument();
    expect(screen.getByText(/never the content/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save preferences' }));
    await waitFor(() => expect(puts).toEqual([{ 'session.invited': true }]));
    expect(state.calls.some((c) => c.method === 'PUT')).toBe(false);
  });

  it('is disabled without an address', async () => {
    setup({ email: null });
    expect(await mailSwitch()).toBeDisabled();
    expect(screen.getByRole('link', { name: 'Set your address' })).toBeInTheDocument();
  });

  it('is disabled when mail is off on the instance', async () => {
    setup({ enabled: false });
    expect(
      await screen.findByText('E-mail alerts are not available on this instance.'),
    ).toBeInTheDocument();
    expect(await mailSwitch()).toBeDisabled();
  });

  it('is disabled when the in-app switch is off', async () => {
    const { user } = setup();
    expect(await mailSwitch()).toBeEnabled();
    await user.click(screen.getByRole('switch', { name: 'Session invitations' }));
    expect(await mailSwitch()).toBeDisabled();
    expect(screen.getByText('Turn on the in-app notification first.')).toBeInTheDocument();
  });
});
