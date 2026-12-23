import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody, makeMe } from '../../test/fixtures';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';
import { makeContext, makeMessage, makeSession, OTHER_USER } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

const reasoner = { id: 'claude-test', display_name: 'Claude Test', context_window: 1000 };

function open(
  session = makeSession({ id: 's1' }),
  reasoning: boolean | null = true,
  messages = [makeMessage({ id: 'm1' })],
) {
  return renderSessions('/sessioni/s1', {
    backend: {
      sessions: [session],
      messages: { s1: messages },
      models: { claude: [{ ...reasoner, reasoning }] },
      contexts: { m2: makeContext({ personal_instructions: true }) },
    },
  });
}

async function openSettings(user: ReturnType<typeof open>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
  await user.click(screen.getByRole('menuitem', { name: 'Impostazioni sessione' }));
  return within(await screen.findByRole('dialog', { name: 'Impostazioni sessione' }));
}

describe('session settings', () => {
  it('sends only what changed: language and reasoning', async () => {
    const { user, backend } = open();
    const dialog = await openSettings(user);
    const toggle = dialog.getByRole('switch', { name: /Ragionamento esteso/ });
    await waitFor(() => expect(toggle).toBeEnabled());
    await user.click(toggle);
    await chooseOption(
      user,
      dialog.getByRole('combobox', { name: 'Lingua delle risposte' }),
      'English',
    );
    await user.click(dialog.getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        answer_language: 'en',
        reasoning: 'on',
      }),
    );
    expect(await screen.findByRole('button', { name: 'Ragionamento esteso: sì' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Lingua: English' })).toBeInTheDocument();
  });

  it('keeps the switch off for a model that cannot reason, and says which', async () => {
    const { user } = open(undefined, null);
    const dialog = await openSettings(user);
    expect(dialog.getByRole('switch', { name: /Ragionamento esteso/ })).toBeDisabled();
    expect(
      await dialog.findByText('claude · claude-test non supporta il ragionamento esteso.'),
    ).toBeInTheDocument();
  });

  it('shows the refusal of the server', async () => {
    const { user } = open();
    server.use(
      http.patch('/api/v1/sessions/:id', () =>
        HttpResponse.json(errorBody('model_without_reasoning'), { status: 422 }),
      ),
    );
    const dialog = await openSettings(user);
    const toggle = dialog.getByRole('switch', { name: /Ragionamento esteso/ });
    await waitFor(() => expect(toggle).toBeEnabled());
    await user.click(toggle);
    await user.click(dialog.getByRole('button', { name: 'Salva' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(
      'Il modello scelto non supporta il ragionamento esteso.',
    );
  });

  it('is not offered to somebody who does not own the session', async () => {
    const { user } = open(
      makeSession({ id: 's1', owned: false, owner_id: OTHER_USER, visibility: 'shared' }),
    );
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    expect(screen.queryByRole('menuitem', { name: 'Impostazioni sessione' })).toBeNull();
  });

  it('shows reasoning tokens under the answer and the personal instructions in the context', async () => {
    const { user } = open(undefined, true, [
      makeMessage({ id: 'm1' }),
      makeMessage({
        id: 'm2',
        seq: 2,
        role: 'assistant',
        content: 'Risposta',
        input_tokens: 2840,
        output_tokens: 512,
        reasoning_tokens: 3076,
        grounding: 'attachments',
      }),
    ]);
    expect(await screen.findByText(/3\.?076 di ragionamento/)).toBeInTheDocument();
    expect(screen.getByText('DAGLI ALLEGATI')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Contesto' }));
    const dialog = await screen.findByRole('dialog', { name: 'Contesto della risposta' });
    expect(
      await within(dialog).findByText(/istruzioni personali di chi l’ha posta/),
    ).toBeInTheDocument();
  });
});

describe('profile: answers', () => {
  it('saves the language and the instructions, and clears them', async () => {
    const me = {
      ...makeMe(),
      answer_language: null,
      answer_language_default: 'it' as const,
      personal_instructions: 'Vecchie',
    };
    const bodies: unknown[] = [];
    const { user } = renderSessions('/account');
    server.use(
      http.get('/api/v1/auth/me', () => HttpResponse.json(me)),
      http.put('/api/v1/auth/me/preferences', async ({ request }) => {
        bodies.push(await request.json());
        return new HttpResponse(null, { status: 204 });
      }),
      http.put('/api/v1/auth/me/instructions', async ({ request }) => {
        bodies.push(await request.json());
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const field = await screen.findByRole('textbox', { name: 'Istruzioni personali' });
    expect(field).toHaveAttribute('maxlength', '4000');
    const select = screen.getByRole('combobox', { name: 'Lingua delle risposte' });
    expect(select).toHaveTextContent('Predefinita dell’istanza (Italiano)');
    await chooseOption(user, select, 'English');
    await user.clear(field);
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    await waitFor(() => expect(bodies).toEqual([{ answer_language: 'en' }, { instructions: '' }]));
  });
});
