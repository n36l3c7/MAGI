import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  makeCollection,
  makeMessage,
  makeSession,
  makeSource,
  OTHER_USER,
} from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const withSources = (extra: Record<string, unknown> = {}) => ({
  sessions: [makeSession()],
  sources: {
    s1: [
      makeSource(),
      makeSource({ document_id: 'd2', title: 'Guida VPN', times_cited: 0, state: 'excluded' }),
      makeSource({ document_id: 'd3', title: 'Vecchio manuale', deleted: true, state: 'pinned' }),
    ],
  },
  messages: {
    s1: [
      makeMessage({ id: 'u1', seq: 1 }),
      makeMessage({
        id: 'a1',
        seq: 2,
        role: 'assistant',
        content: 'Vedi [S1].',
        citations: [
          {
            label: 'S1',
            document_id: 'd1',
            version: 3,
            title: 'Runbook ransomware',
            heading_path: '',
          },
        ],
      }),
    ],
  },
  ...extra,
});

async function openPanel(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Fonti' }));
  return screen.findByRole('dialog', { name: 'Fonti della sessione' });
}

describe('sources panel', () => {
  it('lists documents with times retrieved and cited, state and deleted flag', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: withSources() });
    const panel = await openPanel(user);
    const first = (await within(panel).findByText('Runbook ransomware')).closest('li')!;
    expect(first).toHaveTextContent('Recuperato 3 volte');
    expect(first).toHaveTextContent('citato 1 volte');
    const guide = within(panel).getByText('Guida VPN').closest('li')!;
    expect(within(guide).getByText('Escluso')).toBeInTheDocument();
    const old = within(panel).getByText('Vecchio manuale').closest('li')!;
    expect(within(old).getByText('Documento eliminato')).toBeInTheDocument();
    expect(within(old).getByText('Fissato')).toBeInTheDocument();
  });

  it('pins and excludes with the right requests, and toggles back', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', { backend: withSources() });
    const panel = await openPanel(user);
    await user.click(
      await within(panel).findByRole('button', { name: 'Fissa «Runbook ransomware»' }),
    );
    await waitFor(() =>
      expect(backend.calls.find((c) => c.method === 'PUT')?.body).toEqual({ state: 'pinned' }),
    );
    expect(
      await within(panel).findByRole('button', {
        name: 'Rimuovi il fissaggio di «Runbook ransomware»',
      }),
    ).toBeInTheDocument();

    await user.click(within(panel).getByRole('button', { name: 'Riammetti «Guida VPN»' }));
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.method === 'PUT').at(-1)?.body).toEqual({
        state: 'none',
      }),
    );
    await user.click(within(panel).getByRole('button', { name: 'Escludi «Runbook ransomware»' }));
    await waitFor(() =>
      expect(backend.calls.filter((c) => c.method === 'PUT').at(-1)?.body).toEqual({
        state: 'excluded',
      }),
    );
  });

  it.each([
    ['pinned_limit_reached', /numero massimo di documenti fissati/],
    ['personal_document_in_shared_session', /documento personale non può essere fissato/],
    ['provider_not_allowed', /non può leggere questo documento/],
    ['collection_archived', /collezione è archiviata/],
    ['document_not_found', /non esiste o non è visibile/],
  ])('explains the refusal %s when pinning', async (code, pattern) => {
    const { user } = renderSessions('/sessioni/s1', { backend: withSources() });
    const panel = await openPanel(user);
    server.use(
      http.put('/api/v1/sessions/s1/sources/d1', () =>
        HttpResponse.json(errorBody(code), { status: code === 'document_not_found' ? 404 : 409 }),
      ),
    );
    await user.click(
      await within(panel).findByRole('button', { name: 'Fissa «Runbook ransomware»' }),
    );
    expect(await screen.findByText(pattern)).toBeInTheDocument();
    // The state shown does not change on failure.
    expect(
      within(panel).getByRole('button', { name: 'Fissa «Runbook ransomware»' }),
    ).toBeInTheDocument();
  });

  it('opens the cited version of a document in the reader', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', { backend: withSources() });
    backend.versions['d1@3'] = {
      document_id: 'd1',
      title: 'Runbook ransomware',
      deleted: false,
      number: 3,
      content: 'Contenuto della **versione tre**.',
      note: 'Revisione annuale',
      created_at: '2026-12-10T10:00:00Z',
    };
    const panel = await openPanel(user);
    await user.click(
      await within(panel).findByRole('button', {
        name: 'Apri la versione 3 citata di «Runbook ransomware»',
      }),
    );
    expect(await within(panel).findByText('versione tre')).toBeInTheDocument();
    expect(within(panel).getByText('Versione 3')).toBeInTheDocument();
    expect(within(panel).getByText(/Revisione annuale/)).toBeInTheDocument();
    // A document never cited has no version to open.
    await user.click(within(panel).getByRole('button', { name: 'Torna alle fonti' }));
    expect(within(panel).getAllByText('Mai citato').length).toBeGreaterThan(0);
  });

  it('says clearly when a cited version can no longer be read', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: withSources() });
    const panel = await openPanel(user);
    await user.click(
      await within(panel).findByRole('button', {
        name: 'Apri la versione 3 citata di «Runbook ransomware»',
      }),
    );
    expect(
      await within(panel).findByText(/versione del documento non è più disponibile/),
    ).toBeInTheDocument();
  });

  it('edits the session collections and marks those the provider cannot read', async () => {
    const { user, backend } = renderSessions('/sessioni/s1', {
      backend: withSources({
        collections: [
          makeCollection({ id: 'c1', name: 'Procedure' }),
          makeCollection({ id: 'c2', name: 'Riservate', allowed_providers: ['local'] }),
        ],
      }),
    });
    const panel = await openPanel(user);
    await user.click(await within(panel).findByRole('tab', { name: 'Collezioni della sessione' }));
    expect(await within(panel).findByText(/Nessuna scelta/)).toBeInTheDocument();
    expect(within(panel).getByText('AT FIELD')).toBeInTheDocument();
    await user.click(within(panel).getByRole('checkbox', { name: 'Procedure' }));
    await user.click(within(panel).getByRole('button', { name: 'Salva le collezioni' }));
    await waitFor(() =>
      expect(
        backend.calls.find((c) => c.path === '/sessions/s1/collections' && c.method === 'PUT')
          ?.body,
      ).toEqual({
        collection_ids: ['c1'],
      }),
    );
  });

  it('shows the panel read-only for a session shared by someone else', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: withSources({
        sessions: [
          makeSession({
            owned: false,
            owner_id: OTHER_USER,
            owner_display_name: 'Bruno Verdi',
            visibility: 'shared',
          }),
        ],
      }),
    });
    const panel = await openPanel(user);
    await within(panel).findByText('Runbook ransomware');
    expect(within(panel).queryByRole('button', { name: /Fissa/ })).not.toBeInTheDocument();
    expect(within(panel).queryByRole('button', { name: /Escludi/ })).not.toBeInTheDocument();
    expect(within(panel).queryByText('Collezioni della sessione')).not.toBeInTheDocument();
    // Reading the cited version is still possible.
    expect(
      within(panel).getByRole('button', {
        name: 'Apri la versione 3 citata di «Runbook ransomware»',
      }),
    ).toBeInTheDocument();
  });

  it('contains a failure of the sources list in its own panel', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: withSources() });
    server.use(
      http.get('/api/v1/sessions/s1/sources', () =>
        HttpResponse.json(errorBody('internal'), { status: 500 }),
      ),
    );
    const panel = await openPanel(user);
    expect(await within(panel).findByRole('alert')).toBeInTheDocument();
    // The conversation behind it is untouched.
    expect(
      screen.getByRole('heading', { name: 'Analisi del phishing', level: 1 }),
    ).toBeInTheDocument();
  });
});
