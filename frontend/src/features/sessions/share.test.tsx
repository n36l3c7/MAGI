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
    makeMessage({ id: 'u1', seq: 1, content: 'Question' }),
    makeMessage({ id: 'a1', seq: 2, role: 'assistant', content: 'Answer' }),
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
    const { user } = renderSessions('/sessions/s1', { backend: shared() });
    expect(await screen.findByText('Shared by Bruno Verdi')).toBeInTheDocument();
    expect(screen.getByText('Read only')).toBeInTheDocument();
    expect(screen.queryByLabelText('Your question')).not.toBeInTheDocument();
    // Rename, change model, save, archive and delete live in the overflow menu: not offered.
    // Export and print are everyone's.
    await user.click(screen.getByRole('button', { name: 'More actions' }));
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Pin',
      'Labels…',
      'Export…',
      'Print / PDF',
    ]);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('button', { name: 'Share' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Change model' })).not.toBeInTheDocument();
    // Reading goes on: the answer and its context are available.
    expect(await screen.findByText('Answer')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Context' })).toBeInTheDocument();
  });
});

/** Opens the overflow menu of the top bar and picks a row. */
async function pickFromMenu(user: ReturnType<typeof renderSessions>['user'], item: string) {
  await user.click(await screen.findByRole('button', { name: 'More actions' }));
  await user.click(await screen.findByRole('menuitem', { name: item }));
}

describe('save as research', () => {
  const collections = [
    makeCollection({ id: 'c1', name: 'Ricerche' }),
    makeCollection({ id: 'c2', name: 'Aperta', allowed_providers: ['claude'] }),
  ];

  async function openDialog(user: ReturnType<typeof renderSessions>['user']) {
    await pickFromMenu(user, 'Save as research');
    const dialog = await screen.findByRole('dialog', { name: 'Save as research' });
    await chooseOption(user, await within(dialog).findByLabelText('Collection'), 'c1');
    return dialog;
  }

  it('is explicit: nothing is saved until the user confirms, then offers a link to Resources', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), collections },
    });
    const dialog = await openDialog(user);
    expect(backend.calls.some((c) => c.path.endsWith('save-as-document'))).toBe(false);
    await user.click(within(dialog).getByRole('button', { name: 'Save document' }));
    expect(
      await within(dialog).findByText('Document “Analisi del phishing” created.'),
    ).toBeInTheDocument();
    expect(backend.calls.find((c) => c.path.endsWith('save-as-document'))?.body).toEqual({
      title: 'Analisi del phishing',
      collection_id: 'c1',
    });
    expect(within(dialog).getByRole('link', { name: 'Open in Resources' })).toHaveAttribute(
      'href',
      '/resources/documents/new-doc',
    );
  });

  it.each([
    [409, 'session_empty', /no complete answers to save yet/],
    [409, 'sources_no_longer_available', /no longer available/],
    [409, 'collection_too_open', /No provider allowed by the session sources/],
    [422, 'transcript_too_large', /too long to be saved/],
    [409, 'collection_archived', /collection is archived/],
    [403, 'permission_denied', /You do not have permission/],
  ])('explains the refusal %i %s', async (status, code, pattern) => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages(), collections },
    });
    server.use(
      http.post('/api/v1/sessions/s1/save-as-document', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    const dialog = await openDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Save document' }));
    expect(await within(dialog).findByText(pattern)).toBeInTheDocument();
    // The dialog stays open so the user can pick another collection.
    expect(within(dialog).getByLabelText('Collection')).toBeInTheDocument();
  });

  it('is hidden without the permission to create documents', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { messages: freshMessages() },
      permissions: ['sessions.use'],
    });
    await user.click(await screen.findByRole('button', { name: 'More actions' }));
    expect(await screen.findByRole('menuitem', { name: 'Rename' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'Save as research' })).not.toBeInTheDocument();
  });
});

describe('model change', () => {
  it('validates the new model on the server and shows the refusal in the dialog', async () => {
    const { user, backend } = renderSessions('/sessions/s1', {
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
    await pickFromMenu(user, 'Change model');
    const dialog = await screen.findByRole('dialog', { name: 'Change the session model' });
    const model = await within(dialog).findByLabelText('Model');
    await chooseOption(user, model, 'claude-other');

    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('unknown_model'), { status: 422 }),
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText(/is not offered by the provider/)).toBeInTheDocument();

    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('invalid_model'), { status: 422 }),
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText(/is not accepted/)).toBeInTheDocument();

    server.use(
      http.patch('/api/v1/sessions/s1', () =>
        HttpResponse.json(errorBody('provider_unavailable'), { status: 502 }),
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText(/The provider is not available/)).toBeInTheDocument();

    server.use(
      http.patch('/api/v1/sessions/s1', async ({ request }) => {
        const body = (await request.json()) as { model: string };
        backend.sessions[0]!.model = body.model;
        return HttpResponse.json(backend.sessions[0]);
      }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Change the session model' }),
      ).not.toBeInTheDocument(),
    );
    expect((await screen.findAllByText('claude · claude-other')).length).toBeGreaterThan(0);
  });

  it('renames inline from the header', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: { messages: freshMessages() } });
    await pickFromMenu(user, 'Rename');
    const dialog = await screen.findByRole('dialog', { name: 'Rename session' });
    const field = within(dialog).getByLabelText('Title');
    await user.clear(field);
    await user.type(field, 'Nuovo titolo');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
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
