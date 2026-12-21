import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody, makeProvider } from '../../test/fixtures';
import { makeCollection, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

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

describe('new session', () => {
  it('offers only enabled and configured providers and loads models per provider', async () => {
    const { user } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    const provider = await screen.findByLabelText('Provider');
    expect(
      within(provider)
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Claude', 'Locale']);
    await waitFor(() => expect(screen.getByLabelText('Modello')).toHaveValue('claude-test'));
    await user.selectOptions(provider, 'local');
    await waitFor(() => expect(screen.getByLabelText('Modello')).toHaveValue('llama'));
  });

  it('marks collections the provider cannot read with the AT FIELD mark and keeps them out of the selection', async () => {
    const { user, backend } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    await screen.findByLabelText('Modello');
    const blocked = screen.getByRole('checkbox', { name: 'Incidenti riservati' });
    expect(blocked).toBeDisabled();
    expect(screen.getByText('AT FIELD')).toBeInTheDocument();
    expect(screen.getByText(/non può leggerla/)).toBeInTheDocument();

    // With a provider that may read it, the collection becomes selectable.
    await user.selectOptions(screen.getByLabelText('Provider'), 'local');
    await waitFor(() =>
      expect(screen.getByRole('checkbox', { name: 'Incidenti riservati' })).toBeEnabled(),
    );
    expect(screen.queryByText('AT FIELD')).not.toBeInTheDocument();
    await user.click(screen.getByRole('checkbox', { name: 'Incidenti riservati' }));

    // Back to the first provider: the choice is dropped, not silently kept.
    await user.selectOptions(screen.getByLabelText('Provider'), 'claude');
    await user.click(await screen.findByRole('checkbox', { name: 'Procedure' }));
    await user.click(screen.getByRole('button', { name: 'Crea la sessione' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PUT')?.body).toEqual({
        collection_ids: ['c1'],
      }),
    );
  });

  it('creates the session with the default title and goes to the chat', async () => {
    const { user, backend, router } = renderSessions('/sessioni/nuova', {
      backend: twoProviders(),
    });
    await screen.findByLabelText('Modello');
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Crea la sessione' })).toBeEnabled(),
    );
    await user.click(screen.getByRole('button', { name: 'Crea la sessione' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessioni/s2'));
    expect(backend.calls.find((c) => c.method === 'POST')?.body).toEqual({
      title: 'Nuova sessione',
      provider: 'claude',
      model: 'claude-test',
    });
  });

  it('shows a clear state and a retry when the provider is unreachable', async () => {
    const { user } = renderSessions('/sessioni/nuova', { backend: twoProviders() });
    server.use(
      http.get('/api/v1/providers/claude/models', () =>
        HttpResponse.json(errorBody('provider_unavailable'), { status: 502 }),
      ),
    );
    await screen.findByLabelText('Provider');
    await user.selectOptions(screen.getByLabelText('Provider'), 'local');
    await user.selectOptions(screen.getByLabelText('Provider'), 'claude');
    expect(await screen.findByText(/Il provider non risponde/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Crea la sessione' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );

    server.use(
      http.get('/api/v1/providers/claude/models', () =>
        HttpResponse.json([
          { id: 'claude-test', display_name: 'Claude Test', context_window: null },
        ]),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Riprova' }));
    await waitFor(() => expect(screen.getByLabelText('Modello')).toHaveValue('claude-test'));
  });

  it('says so when no provider is usable', async () => {
    renderSessions('/sessioni/nuova', {
      backend: { providers: [makeProvider({ configured: false })] },
    });
    expect(await screen.findByText(/Nessun provider è attivo/)).toBeInTheDocument();
  });
});
