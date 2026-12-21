import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody, makeProvider } from '../../test/fixtures';
import { frame, makeCollection, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { chooseOption, openSelect } from '../../test/select';

const twoProviders = () => ({
  providers: [
    makeProvider({ id: 'claude', display_name: 'Claude' }),
    makeProvider({ id: 'local', display_name: 'Locale', kind: 'ollama' }),
    makeProvider({ id: 'gemini', display_name: 'Gemini', configured: false }),
    makeProvider({ id: 'openai', display_name: 'OpenAI', enabled: false }),
  ],
  models: {
    claude: [{ id: 'claude-test', display_name: 'Claude Test', context_window: null }],
    local: [{ id: 'llama', display_name: 'llama', context_window: null }],
  },
  collections: [
    makeCollection({ id: 'c1', name: 'Procedure', allowed_providers: ['claude', 'local'] }),
    makeCollection({ id: 'c2', name: 'Incidenti riservati', allowed_providers: ['local'] }),
  ],
  sessions: [makeSession()],
});

/** Opens the chip popover of the composer: «Modello» or «Collezioni». */
async function openChip(user: ReturnType<typeof renderSessions>['user'], name: RegExp) {
  await user.click(await screen.findByRole('button', { name }));
  return within(await screen.findByRole('dialog'));
}

describe('new session', () => {
  it('is an empty state with a title, a composer and plain starters that only fill the field', async () => {
    const { user, backend } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    expect(
      await screen.findByRole('heading', { level: 1, name: /Cosa esaminiamo oggi\?/ }),
    ).toBeInTheDocument();
    const field = screen.getByRole('textbox', { name: 'La tua domanda' });
    await user.click(screen.getByRole('button', { name: /Triage di un alert/ }));
    expect((field as HTMLTextAreaElement).value).toContain('Ho ricevuto questo alert');
    expect(field).toHaveFocus();
    // Nothing was created or sent.
    expect(backend.calls.some((c) => c.method === 'POST')).toBe(false);
  });

  it('offers only enabled and configured providers and loads models per provider', async () => {
    const { user } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    const chip = await screen.findByRole('button', { name: /Modello: Claude · Claude Test/ });
    expect(chip).toBeInTheDocument();
    const popover = await openChip(user, /^Modello:/);
    const provider = popover.getByLabelText('Provider');
    expect((await openSelect(user, provider)).map((o) => o.textContent)).toEqual([
      'Claude',
      'Locale',
    ]);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(popover.getByLabelText('Modello')).toHaveValue('claude-test'));
    await chooseOption(user, provider, 'local');
    await waitFor(() => expect(popover.getByLabelText('Modello')).toHaveValue('llama'));
    expect(screen.getByRole('button', { name: /Modello: Locale · llama/ })).toBeInTheDocument();
  });

  it('marks collections the provider cannot read with the AT FIELD mark and keeps them out of the selection', async () => {
    const { user, backend } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    await screen.findByRole('button', { name: /Modello: Claude · Claude Test/ });
    const popover = await openChip(user, /^Collezioni:/);
    const blocked = popover.getByRole('checkbox', { name: 'Incidenti riservati' });
    expect(blocked).toBeDisabled();
    expect(popover.getByText('AT FIELD')).toBeInTheDocument();
    expect(popover.getByText(/non può leggerla/)).toBeInTheDocument();

    // With a provider that may read it, the collection becomes selectable.
    const model = await openChip(user, /^Modello:/);
    await chooseOption(user, model.getByLabelText('Provider'), 'local');
    const collections = await openChip(user, /^Collezioni:/);
    await waitFor(() =>
      expect(collections.getByRole('checkbox', { name: 'Incidenti riservati' })).toBeEnabled(),
    );
    expect(collections.queryByText('AT FIELD')).not.toBeInTheDocument();
    await user.click(collections.getByRole('checkbox', { name: 'Incidenti riservati' }));

    // Back to the first provider: the choice is dropped, not silently kept.
    const again = await openChip(user, /^Modello:/);
    await chooseOption(user, again.getByLabelText('Provider'), 'claude');
    const last = await openChip(user, /^Collezioni:/);
    await user.click(await last.findByRole('checkbox', { name: 'Procedure' }));
    await user.type(screen.getByRole('textbox', { name: 'La tua domanda' }), 'Domanda');
    await user.click(screen.getByRole('button', { name: 'Invia' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PUT')?.body).toEqual({
        collection_ids: ['c1'],
      }),
    );
  });

  it('keeps send disabled until there is a question', async () => {
    const { user } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    await screen.findByRole('button', { name: /Modello: Claude · Claude Test/ });
    expect(screen.getByRole('button', { name: 'Invia' })).toBeDisabled();
    await user.type(screen.getByRole('textbox', { name: 'La tua domanda' }), 'Ciao');
    expect(screen.getByRole('button', { name: 'Invia' })).toBeEnabled();
  });

  it('creates the session from the first question, opens the chat and sends it', async () => {
    const { user, backend, router } = renderSessions('/sessioni/nuova', {
      backend: {
        ...twoProviders(),
        stream: {
          frames: [
            frame('phase', { phase: 'balthasar' }),
            frame('delta', { text: 'Risposta' }),
            frame('done', {
              message_id: 'a1',
              stop_reason: 'end_turn',
              usage: { input_tokens: 1, output_tokens: 1 },
              citations: [],
              context: { total_tokens: 10, items: 0, cited: 0 },
            }),
          ],
          saved: { id: 'a1', content: 'Risposta', model: 'claude-test', citations: [] },
        },
      },
    });
    await screen.findByRole('button', { name: /Modello: Claude · Claude Test/ });
    await user.type(
      screen.getByRole('textbox', { name: 'La tua domanda' }),
      'Che cos’è un beacon?{Enter}',
    );
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni/s2'));
    expect(backend.calls.find((c) => c.method === 'POST')?.body).toEqual({
      title: 'Che cos’è un beacon?',
      provider: 'claude',
      model: 'claude-test',
    });
    // The chat sent the question as soon as it opened.
    await waitFor(() =>
      expect(
        backend.calls.some((c) => c.method === 'POST' && c.path.endsWith('/sessions/s2/messages')),
      ).toBe(true),
    );
    // The state was consumed: going back and forward must not send it again.
    expect(router.state.location.state).toBeNull();
  });

  it('shows a clear state and a retry when the provider is unreachable', async () => {
    const { user } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    server.use(
      http.get('/api/v1/providers/claude/models', () =>
        HttpResponse.json(errorBody('provider_unavailable'), { status: 502 }),
      ),
    );
    await screen.findByRole('button', { name: /^Modello:/ });
    const popover = await openChip(user, /^Modello:/);
    await chooseOption(user, popover.getByLabelText('Provider'), 'local');
    await chooseOption(user, popover.getByLabelText('Provider'), 'claude');
    // The popover shows the problem too; closed, the page keeps saying it.
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(await screen.findByText(/Il provider non risponde/)).toBeInTheDocument();
    await user.type(screen.getByRole('textbox', { name: 'La tua domanda' }), 'Ciao');
    expect(screen.getByRole('button', { name: 'Invia' })).toBeDisabled();

    server.use(
      http.get('/api/v1/providers/claude/models', () =>
        HttpResponse.json([
          { id: 'claude-test', display_name: 'Claude Test', context_window: null },
        ]),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Riprova' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Invia' })).toBeEnabled());
  });

  it('says so when no provider is usable', async () => {
    renderSessions('/sessioni/nuova', {
      backend: { providers: [makeProvider({ configured: false })] },
    });
    expect(await screen.findByText(/Nessun provider è attivo/)).toBeInTheDocument();
  });
});
