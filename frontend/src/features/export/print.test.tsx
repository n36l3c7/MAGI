import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { D_RUNBOOK, EDITOR_PERMISSIONS, makeDocument } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { errorBody } from '../../test/fixtures';
import { makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

afterEach(() => vi.restoreAllMocks());

const citation = (label: string, id: string, title: string, version = 2) => ({
  label,
  document_id: id,
  version,
  title,
  heading_path: 'Contenimento',
});

const thread = () => [
  makeMessage({
    id: 'm1',
    seq: 1,
    content: 'Come isolo l’host?',
    author_display_name: 'Alice Rossi',
  }),
  makeMessage({
    id: 'm2',
    seq: 2,
    role: 'assistant',
    model: 'claude-test',
    content: 'Isola l’host dalla rete **subito** [S1].',
    citations: [citation('S1', 'd1', 'Runbook ransomware')],
  }),
  makeMessage({ id: 'm3', seq: 3, content: 'E per la VPN?' }),
  makeMessage({
    id: 'm4',
    seq: 4,
    role: 'assistant',
    content: '',
    redacted: true,
    citations: [],
  }),
];

function serveDocuments(tlp: string | null = 'amber') {
  server.use(
    http.get('/api/v1/sessions/:id/export/meta', () => HttpResponse.json({ tlp })),
    http.get('/api/v1/documents/:id', ({ params }) => {
      const tlp = params['id'] === 'd1' ? 'amber' : 'green';
      return HttpResponse.json(
        makeDocument({ id: String(params['id']), title: `Documento ${String(params['id'])}`, tlp }),
      );
    }),
  );
}

describe('session print page', () => {
  it('shows the header, the thread, the sources and the strictest TLP, with no shell', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => undefined);
    const { user } = renderSessions('/sessioni/s1/stampa', {
      backend: {
        sessions: [makeSession({ id: 's1', title: 'Analisi del phishing' })],
        messages: {
          s1: [
            ...thread().slice(0, 2),
            makeMessage({
              id: 'm5',
              seq: 5,
              role: 'assistant',
              content: 'Altro.',
              citations: [citation('S1', 'd2', 'Guida VPN', 1)],
            }),
          ],
        },
      },
    });
    serveDocuments();

    expect(
      await screen.findByRole('heading', { name: 'Analisi del phishing', level: 1 }),
    ).toBeInTheDocument();
    // Owner, model, and who exported it.
    expect(screen.getByText('claude · claude-test')).toBeInTheDocument();
    expect(screen.getByText(/Esportato da MAGI il .* · Alice Rossi/)).toBeInTheDocument();
    // Both documents are readable: the banner is the stricter one (AMBER over GREEN).
    await waitFor(() => expect(screen.getByRole('note')).toHaveTextContent('TLP:AMBER'));
    // Thread and sources of each answer.
    expect(screen.getByText('Come isolo l’host?')).toBeInTheDocument();
    expect(screen.getByText('subito')).toBeInTheDocument();
    expect(screen.getByText(/\[S1\] Runbook ransomware \(v2\) · Contenimento/)).toBeInTheDocument();
    expect(screen.getByText(/\[S1\] Guida VPN \(v1\)/)).toBeInTheDocument();
    // No sidebar, no navigation: outside the shell.
    expect(screen.queryByRole('navigation', { name: 'Navigazione principale' })).toBeNull();
    expect(screen.queryByRole('complementary')).toBeNull();
    // The print button calls the browser's print and is not part of the printed page.
    const button = screen.getByRole('button', { name: 'Stampa' });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    expect(print).toHaveBeenCalledTimes(1);
  });

  it('prints the same placeholder as the message list for an answer the reader may not see', async () => {
    renderSessions('/sessioni/s1/stampa', {
      backend: {
        sessions: [makeSession({ id: 's1', title: 'Analisi del phishing' })],
        messages: { s1: thread().slice(2) },
      },
    });
    expect(
      await screen.findByText('Risposta non visibile: usa fonti a cui non hai accesso.'),
    ).toBeInTheDocument();
    // Nothing is cited, so no source carries a marking.
    expect(screen.getByRole('note')).toHaveTextContent('Nessuna fonte classificata');
  });

  it('says so when the session is not available', async () => {
    renderSessions('/sessioni/zzz/stampa', { backend: { sessions: [] } });
    expect(await screen.findByRole('alert')).toHaveTextContent('Sessione non disponibile.');
  });

  it('does not read a document the reader cannot open as a marking', async () => {
    server.use(
      http.get('/api/v1/documents/:id', () =>
        HttpResponse.json(errorBody('document_not_found'), { status: 404 }),
      ),
    );
    renderSessions('/sessioni/s1/stampa', {
      backend: {
        sessions: [makeSession({ id: 's1' })],
        messages: { s1: thread().slice(0, 2) },
      },
    });
    const note = await screen.findByRole('note');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Stampa' })).toBeEnabled());
    expect(note).toHaveTextContent('Nessuna fonte classificata');
  });
});

describe('session print page banner', () => {
  const open = () =>
    renderSessions('/sessioni/s1/stampa', {
      backend: {
        sessions: [makeSession({ id: 's1', title: 'Analisi del phishing' })],
        messages: { s1: thread().slice(0, 2) },
      },
    });

  it('takes the marking from the export meta, not from the cited documents', async () => {
    let documentCalls = 0;
    open();
    serveDocuments('red');
    server.use(
      http.get('/api/v1/documents/:id', () => {
        documentCalls += 1;
        return HttpResponse.json(makeDocument({ id: 'd1', title: 'Doc', tlp: 'clear' }));
      }),
    );
    await waitFor(() => expect(screen.getByRole('note')).toHaveTextContent('TLP:RED'));
    expect(documentCalls).toBe(0);
  });

  it('says no source is classified when the meta has no marking', async () => {
    open();
    serveDocuments(null);
    await screen.findByRole('heading', { name: 'Analisi del phishing', level: 1 });
    await waitFor(() =>
      expect(screen.getByRole('note')).toHaveTextContent('Nessuna fonte classificata'),
    );
  });
});

describe('document print page', () => {
  it('shows title, author, collection, date, TLP and the text, with no shell', async () => {
    const print = vi.spyOn(window, 'print').mockImplementation(() => undefined);
    const { user } = renderResources(`/risorse/documenti/${D_RUNBOOK}/stampa`, EDITOR_PERMISSIONS);
    expect(
      await screen.findByRole('heading', { name: 'Runbook ransomware', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getByRole('note')).toHaveTextContent('TLP:AMBER');
    const head = screen.getByRole('banner');
    expect(within(head).getByText('Alice Rossi')).toBeInTheDocument();
    await waitFor(() => expect(within(head).getByText('Incident response')).toBeInTheDocument());
    expect(screen.getByRole('heading', { name: 'Ransomware' })).toBeInTheDocument();
    expect(screen.getByText(/Esportato da MAGI il .* · Alice Rossi/)).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: 'Navigazione principale' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Stampa' }));
    expect(print).toHaveBeenCalledTimes(1);
  });

  it('prints the version in ?version= instead of the current text', async () => {
    renderResources(`/risorse/documenti/${D_RUNBOOK}/stampa?version=1`, EDITOR_PERMISSIONS);
    expect(
      await screen.findByRole('heading', { name: 'Runbook ransomware', level: 1 }),
    ).toBeInTheDocument();
    const head = screen.getByRole('banner');
    expect(within(head).getByText('Versione')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Stampa' })).toBeEnabled();
  });

  it('says so when the document cannot be read', async () => {
    renderResources(
      '/risorse/documenti/00000000-0000-4000-8000-000000000000/stampa',
      EDITOR_PERMISSIONS,
    );
    expect(await screen.findByRole('alert')).toHaveTextContent('Documento non disponibile.');
  });
});
