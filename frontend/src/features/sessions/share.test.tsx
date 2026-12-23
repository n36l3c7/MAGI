import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  makeCollection,
  makeMessage,
  makeSession,
  OTHER_USER,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { chooseOption } from '../../test/select';

const freshMessages = () => ({
  s1: [
    makeMessage({ id: 'u1', seq: 1, content: 'Domanda' }),
    makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: 'Risposta' }),
  ],
});

describe('read-only mode', () => {
  const shared = () => ({
    sessions: [
      makeSession({
        owned: false,
        owner_id: OTHER_USER,
        owner_display_name: 'Bruno Verdi',
        visibility: 'shared',
      }),
    ],
    messages: freshMessages(),
  });

  it('shows who shared it and offers no composer, rename, share or model change', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: shared() });
    expect(await screen.findByText('Condivisa da Bruno Verdi')).toBeInTheDocument();
    expect(screen.getByText('Sola lettura')).toBeInTheDocument();
    expect(screen.queryByLabelText('La tua domanda')).not.toBeInTheDocument();
    // Rename, change model, save, archive and delete live in the overflow menu: not offered.
    // Export and print are everyone's.
    await user.click(screen.getByRole('button', { name: 'Altre azioni' }));
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Fissa',
      'Etichette…',
      'Esporta…',
      'Stampa / PDF',
    ]);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('button', { name: 'Condividi' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cambia modello' })).not.toBeInTheDocument();
    // Reading goes on: the answer and its context are available.
    expect(await screen.findByText('Risposta')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Contesto' })).toBeInTheDocument();
  });
});

/** Opens the overflow menu of the top bar and picks a row. */
async function pickFromMenu(user: ReturnType<typeof renderSessions>['user'], item: string) {
  await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
  await user.click(await screen.findByRole('menuitem', { name: item }));
}

describe('save as research', () => {
  const collections = [
    makeCollection({ id: 'c1', name: 'Ricerche' }),
    makeCollection({ id: 'c2', name: 'Aperta', allowed_providers: ['claude'] }),
  ];

  async function openDialog(user: ReturnType<typeof renderSessions>['user']) {
    await pickFromMenu(user, 'Salva come ricerca');
    const dialog = await screen.findByRole('dialog', { name: 'Salva come ricerca' });
    await chooseOption(user, await within(dialog).findByLabelText('Collezione'), 'c1');
    return dialog;
  }

  it('is explicit: nothing is saved until the user confirms, then offers a link to Resources', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), collections },
    });
    const dialog = await openDialog(user);
    expect(backend.calls.some((c) => c.path.endsWith('save-as-document'))).toBe(false);
    await user.click(within(dialog).getByRole('button', { name: 'Salva il documento' }));
    expect(
      await within(dialog).findByText('Documento «Analisi del phishing» creato.'),
    ).toBeInTheDocument();
    expect(backend.calls.find((c) => c.path.endsWith('save-as-document'))?.body).toEqual({
      title: 'Analisi del phishing',
      collection_id: 'c1',
    });
    expect(within(dialog).getByRole('link', { name: 'Apri in Risorse' })).toHaveAttribute(
      'href',
      '/risorse/documenti/new-doc',
    );
  });

  it.each([
    [409, 'session_empty', /non ha ancora risposte complete/],
    [409, 'sources_no_longer_available', /non sono più disponibili/],
    [409, 'collection_too_open', /Nessun provider ammesso dalle fonti/],
    [422, 'transcript_too_large', /troppo lunga per essere salvata/],
    [409, 'collection_archived', /collezione è archiviata/],
    [403, 'permission_denied', /Non hai i permessi/],
  ])('explains the refusal %i %s', async (status, code, pattern) => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages(), collections },
    });
    server.use(
      http.post('/api/v1/sessions/s1/save-as-document', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    const dialog = await openDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Salva il documento' }));
    expect(await within(dialog).findByText(pattern)).toBeInTheDocument();
    // The dialog stays open so the user can pick another collection.
    expect(within(dialog).getByLabelText('Collezione')).toBeInTheDocument();
  });

  it('is hidden without the permission to create documents', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages() },
      permissions: ['sessions.use'],
    });
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    expect(await screen.findByRole('menuitem', { name: 'Rinomina' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Salva come ricerca' })).not.toBeInTheDocument();
  });
});

describe('model change', () => {
  it('validates the new model on the server and shows the refusal in the dialog', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: {
        messages: freshMessages(),
        providers: [{ ...ALL_PROVIDER('claude', 'Claude') }],
        models: {
          claude: [
            { id: 'claude-test', display_name: 'Claude Test', context_window: null },
            { id: 'claude-other', display_name: 'Claude Other', context_window: null },
          ],
        },
      },
    });
    await pickFromMenu(user, 'Cambia modello');
    const dialog = await screen.findByRole('dialog', { name: 'Cambia il modello della sessione' });
    const model = await within(dialog).findByLabelText('Modello');
    await chooseOption(user, model, 'claude-other');

    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('unknown_model'), { status: 422 }),
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    expect(await within(dialog).findByText(/non è offerto dal provider/)).toBeInTheDocument();

    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('invalid_model'), { status: 422 }),
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    expect(await within(dialog).findByText(/non è accettabile/)).toBeInTheDocument();

    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('provider_unavailable'), { status: 502 }),
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    expect(await within(dialog).findByText(/Il provider non è disponibile/)).toBeInTheDocument();

    server.use(
      http.patch('/api/v1/sessions/s1', async ({ request }) => {
        const body = (await request.json()) as { model: string };
        backend.sessions[0]!.model = body.model;
        return HttpResponse.json(backend.sessions[0]);
      }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Cambia il modello della sessione' }),
      ).not.toBeInTheDocument(),
    );
    expect((await screen.findAllByText('claude · claude-other')).length).toBeGreaterThan(0);
  });

  it('renames inline from the header', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: { messages: freshMessages() } });
    await pickFromMenu(user, 'Rinomina');
    const dialog = await screen.findByRole('dialog', { name: 'Rinomina la sessione' });
    const field = within(dialog).getByLabelText('Titolo');
    await user.clear(field);
    await user.type(field, 'Nuovo titolo');
    await user.click(within(dialog).getByRole('button', { name: 'Salva' }));
    expect(
      await screen.findByRole('heading', { name: 'Nuovo titolo', level: 1 }),
    ).toBeInTheDocument();
  });
});

function ALL_PROVIDER(id: string, name: string) {
  return {
    id,
    display_name: name,
    kind: 'anthropic',
    enabled: true,
    configured: true,
    requires_key: true,
    credential: 'api_key' as const,
    allows_custom_base_url: false,
    key_source: 'environment' as const,
    health: { status: 'ok' as const, detail: '' },
  };
}
