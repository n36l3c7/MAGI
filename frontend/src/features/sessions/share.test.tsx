import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  frame,
  makeCollection,
  makeMessage,
  makeSession,
  OTHER_USER,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const freshMessages = () => ({
  s1: [
    makeMessage({ id: 'u1', seq: 1, content: 'Domanda' }),
    makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: 'Risposta' }),
  ],
});

describe('sharing', () => {
  it('shares a session directly when no personal source was used', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages() },
    });
    await user.click(await screen.findByRole('switch', { name: 'Condivisa con il team' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        visibility: 'shared',
      }),
    );
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: 'Condivisa con il team' })).toBeChecked(),
    );
  });

  it('asks for acknowledgement when personal sources were used, explaining what readers see, then re-sends with the flag', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages() },
    });
    let attempts = 0;
    server.use(
      http.patch('/api/v1/sessions/s1', async ({ request }) => {
        const body = (await request.json()) as { acknowledge_personal_sources?: boolean };
        attempts += 1;
        if (!body.acknowledge_personal_sources) {
          return HttpResponse.json(
            {
              detail: {
                code: 'personal_sources_require_acknowledgement',
                message: 'm',
                personal_sources: 2,
              },
            },
            { status: 409 },
          );
        }
        backend.sessions[0]!.visibility = 'shared';
        return HttpResponse.json(backend.sessions[0]);
      }),
    );
    await user.click(await screen.findByRole('switch', { name: 'Condivisa con il team' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Condividere anche le fonti personali?',
    });
    expect(within(dialog).getByText('Documenti personali coinvolti: 2.')).toBeInTheDocument();
    expect(
      within(dialog).getByText(/non potrà aprire i tuoi documenti personali/),
    ).toBeInTheDocument();
    expect(within(dialog).getByText(/comunque riportare parti/)).toBeInTheDocument();
    expect(attempts).toBe(1);

    await user.click(within(dialog).getByRole('button', { name: 'Condividi comunque' }));
    await waitFor(() => expect(attempts).toBe(2));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Condividere anche le fonti personali?' }),
      ).not.toBeInTheDocument(),
    );
    expect(await screen.findByRole('switch', { name: 'Condivisa con il team' })).toBeChecked();
  });

  it('cancelling the acknowledgement leaves the session private', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: { messages: freshMessages() } });
    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('personal_sources_require_acknowledgement'), { status: 409 }),
      ),
    );
    await user.click(await screen.findByRole('switch', { name: 'Condivisa con il team' }));
    const dialog = await screen.findByRole('dialog', {
      name: 'Condividere anche le fonti personali?',
    });
    await user.click(within(dialog).getByRole('button', { name: 'Annulla' }));
    expect(screen.getByRole('switch', { name: 'Condivisa con il team' })).not.toBeChecked();
  });

  it('explains a refusal while an answer is streaming, and blocks the switch locally', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        messages: freshMessages(),
        stream: { frames: [frame('phase', { phase: 'balthasar' })], hang: true },
      },
    });
    const box = await screen.findByLabelText('La tua domanda');
    await user.type(box, 'Domanda{Enter}');
    const toggle = screen.getByRole('switch', { name: 'Condivisa con il team' });
    await waitFor(() => expect(toggle).toBeDisabled());
    expect(
      screen.getByText(/Non puoi cambiare la condivisione mentre arriva una risposta/),
    ).toBeInTheDocument();
  });

  it('shows the server refusal to share while streaming (409 stream_in_progress)', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: { messages: freshMessages() } });
    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('stream_in_progress'), { status: 409 }),
      ),
    );
    await user.click(await screen.findByRole('switch', { name: 'Condivisa con il team' }));
    expect(await screen.findByText(/sta già arrivando una risposta/)).toBeInTheDocument();
  });

  it('stops sharing again with a single click', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: { sessions: [makeSession({ visibility: 'shared' })], messages: freshMessages() },
    });
    await user.click(await screen.findByRole('switch', { name: 'Condivisa con il team' }));
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
        visibility: 'private',
      }),
    );
  });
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
    renderSessions('/sessioni/s1', { backend: shared() });
    expect(await screen.findByText('Condivisa da Bruno Verdi')).toBeInTheDocument();
    expect(screen.getByText(/puoi leggerla ma non scrivere/)).toBeInTheDocument();
    expect(screen.queryByLabelText('La tua domanda')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Rinomina' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cambia modello' })).not.toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: 'Condivisa con il team' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Salva come ricerca' })).not.toBeInTheDocument();
    // Reading goes on: the answer and its context are available.
    expect(await screen.findByText('Risposta')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Contesto' })).toBeInTheDocument();
  });
});

describe('save as research', () => {
  const collections = [
    makeCollection({ id: 'c1', name: 'Ricerche' }),
    makeCollection({ id: 'c2', name: 'Aperta', allowed_providers: ['claude'] }),
  ];

  async function openDialog(user: ReturnType<typeof renderSessions>['user']) {
    await user.click(await screen.findByRole('button', { name: 'Salva come ricerca' }));
    const dialog = await screen.findByRole('dialog', { name: 'Salva come ricerca' });
    await user.selectOptions(await within(dialog).findByLabelText('Collezione'), 'c1');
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
    renderSessions('/sessioni/s1', {
      backend: { messages: freshMessages() },
      permissions: ['sessions.use'],
    });
    await screen.findByRole('button', { name: 'Fonti' });
    expect(screen.queryByRole('button', { name: 'Salva come ricerca' })).not.toBeInTheDocument();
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
    await user.click(await screen.findByRole('button', { name: 'Cambia modello' }));
    const dialog = await screen.findByRole('dialog', { name: 'Cambia il modello della sessione' });
    const model = await within(dialog).findByLabelText('Modello');
    await user.selectOptions(model, 'claude-other');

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
    expect(await screen.findByText('claude · claude-other')).toBeInTheDocument();
  });

  it('renames inline from the header', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: { messages: freshMessages() } });
    await user.click(await screen.findByRole('button', { name: 'Rinomina' }));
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
