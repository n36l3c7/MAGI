import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const RULE = 'Second person to restore a deleted user';

function open(source: 'environment' | 'database' = 'environment', failure: string | null = null) {
  mockAuthServer(makeMe({ permissions: ['settings.manage'] }));
  const calls: { method: string; body: unknown }[] = [];
  let value = source === 'environment';
  let failing = failure;
  const answer = () => ({
    editable: [
      {
        key: 'user_restore_second_approver',
        group: 'governance',
        type: 'bool',
        value,
        default: true,
        min: null,
        max: null,
        source: value ? 'environment' : 'database',
      },
    ],
    readonly: [],
  });
  const refuse = () => {
    const code = failing;
    failing = null;
    return code ? HttpResponse.json(errorBody(code), { status: 403 }) : null;
  };
  server.use(
    http.get('*/api/v1/settings/mail', () =>
      HttpResponse.json(errorBody('not_found'), { status: 404 }),
    ),
    http.get('*/api/v1/settings', () => HttpResponse.json(answer())),
    http.patch('*/api/v1/settings', async ({ request }) => {
      calls.push({ method: 'PATCH', body: await request.json() });
      const refused = refuse();
      if (refused) return refused;
      value = !value;
      return HttpResponse.json(answer());
    }),
    http.post('*/api/v1/settings/user_restore_second_approver/reset', async ({ request }) => {
      calls.push({ method: 'POST', body: await request.json() });
      value = true;
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return { ...renderApp('/status/settings'), calls };
}

const turnOff = async (app: ReturnType<typeof open>) => {
  await app.user.click(await screen.findByRole('switch', { name: new RegExp(RULE) }));
  await app.user.click(screen.getByRole('button', { name: /^Save the changes of group/ }));
  return within(await screen.findByRole('dialog', { name: 'Confirm it is you' }));
};
const password = { selector: 'input' };

describe('Settings: the approval of restores', () => {
  it('is changed only after the person confirms who they are', async () => {
    const app = open();
    expect(await screen.findByText(/only the approver sees the temporary/)).toBeInTheDocument();
    const dialog = await turnOff(app);
    expect(dialog.getByText(/one person alone can restore/)).toBeInTheDocument();
    expect(app.calls).toHaveLength(0);
    const confirm = dialog.getByRole('button', { name: 'Confirm' });
    expect(confirm).toBeDisabled();
    await app.user.type(dialog.getByLabelText(/current password/i, password), 'mine');
    await app.user.click(confirm);
    await screen.findByText('Settings saved.');
    expect(app.calls).toEqual([
      {
        method: 'PATCH',
        body: { settings: { user_restore_second_approver: false }, current_password: 'mine' },
      },
    ]);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it.each([
    ['insufficient_privilege', 'Changing this setting needs every permission.'],
    ['invalid_password', 'The current password is missing or wrong.'],
  ])('says why it was refused: %s', async (code, message) => {
    const app = open('environment', code);
    const dialog = await turnOff(app);
    await app.user.type(dialog.getByLabelText(/current password/i, password), 'mine');
    await app.user.click(dialog.getByRole('button', { name: 'Confirm' }));
    expect(await dialog.findByText(message)).toBeInTheDocument();
    // A password is not kept.
    expect(dialog.getByLabelText(/current password/i, password)).toHaveValue('');
  });

  it('is reset with the same confirmation', async () => {
    const app = open('database');
    await app.user.click(await screen.findByRole('button', { name: /^Reset .* to default/ }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Confirm it is you' }));
    expect(app.calls).toHaveLength(0);
    await app.user.type(dialog.getByLabelText(/current password/i, password), 'mine');
    await app.user.click(dialog.getByRole('button', { name: 'Confirm' }));
    await waitFor(() =>
      expect(app.calls).toEqual([{ method: 'POST', body: { current_password: 'mine' } }]),
    );
  });
});
