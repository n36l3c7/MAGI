import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { D_RUNBOOK, EDITOR_PERMISSIONS } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { errorBody } from '../../test/fixtures';
import { server } from '../../test/server';
import { mockExportEndpoints, stubDownloads } from '../../test/wave12';

afterEach(() => vi.restoreAllMocks());

const chat = () => ({
  sessions: [makeSession({ id: 's1', title: 'Analisi del phishing' })],
  messages: { s1: [makeMessage({ id: 'm1' })] },
});

async function openExportDialog(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'More actions' }));
  await user.click(screen.getByRole('menuitem', { name: 'Export…' }));
  return screen.findByRole('dialog', { name: 'Export session' });
}

describe('session export', () => {
  it('downloads the file with the server name and asks for the sources by default', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    const calls = mockExportEndpoints();
    const dialog = await openExportDialog(user);
    expect(within(dialog).getByRole('checkbox', { name: /Include sources/ })).toBeChecked();
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('esportazione-server.md');
    await expect(saved[0]!.text).resolves.toBe('# Esportazione\n');
    expect(calls).toEqual([
      { path: '/sessions/s1/export', query: { format: 'markdown', sources: 'true' } },
    ]);
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Export session' })).not.toBeInTheDocument(),
    );
  });

  it('leaves the sources out when the option is off and falls back to <title>.md', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    const calls = mockExportEndpoints({ disposition: null });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('checkbox', { name: /Include sources/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('Analisi del phishing.md');
    expect(calls[0]!.query).toEqual({ format: 'markdown', sources: 'false' });
  });

  it('reads an UTF-8 name of the Content-Disposition header', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    mockExportEndpoints({ disposition: "attachment; filename*=UTF-8''Sessione%20%C3%A8.md" });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    await waitFor(() => expect(saved[0]?.name).toBe('Sessione è.md'));
  });

  it('shows a failed export in the dialog and keeps it open', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    mockExportEndpoints({ status: 404 });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/not found/);
    expect(saved).toHaveLength(0);
  });

  it('opens the print page in a new tab from the menu', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    await user.click(await screen.findByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Print / PDF' }));
    expect(open).toHaveBeenCalledWith('/sessions/s1/print', '_blank', 'noopener');
  });

  it('is offered by the context menu of a list row, also on a session of someone else', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderSessions('/sessions', {
      backend: {
        sessions: [
          makeSession({
            id: 's2',
            title: 'Incident DNS',
            owned: false,
            owner_display_name: 'Bruno Verdi',
            visibility: 'shared',
          }),
        ],
      },
    });
    const table = await screen.findByRole('table');
    const row = (await within(table).findByRole('link', { name: 'Incident DNS' })).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.getAllByRole('menuitem').map((item) => item.textContent)).toEqual([
      'OpenEnter',
      'Pin',
      'Labels…',
      'Export…',
      'Print / PDF',
    ]);
    await user.click(screen.getByRole('menuitem', { name: 'Print / PDF' }));
    expect(open).toHaveBeenCalledWith('/sessions/s2/print', '_blank', 'noopener');
  });

  it('is in the palette while a session is open, and only then', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    await screen.findByRole('heading', { name: 'Analisi del phishing', level: 1 });
    await user.keyboard('{Control>}k{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' });
    await user.click(await within(palette).findByRole('option', { name: /Export session/ }));
    expect(await screen.findByRole('dialog', { name: 'Export session' })).toBeInTheDocument();
  });

  it('is not in the palette on the list', async () => {
    const { user } = renderSessions('/sessions', { backend: chat() });
    await screen.findByRole('table');
    await user.keyboard('{Control>}k{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' });
    expect(within(palette).queryByRole('option', { name: /Export session/ })).toBeNull();
  });
});

describe('document export', () => {
  it('exports the current text from the page menu, without a version', async () => {
    const saved = stubDownloads();
    const { user } = renderResources(`/resources/documents/${D_RUNBOOK}`, EDITOR_PERMISSIONS);
    const calls = mockExportEndpoints({ disposition: 'attachment; filename="runbook.md"' });
    await user.click(await screen.findByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Export to Markdown' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('runbook.md');
    expect(calls).toEqual([
      { path: `/documents/${D_RUNBOOK}/export`, query: { format: 'markdown' } },
    ]);
    expect(await screen.findByText('Export downloaded.')).toBeInTheDocument();
  });

  it('exports the version being viewed, with its number, and prints it', async () => {
    const saved = stubDownloads();
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderResources(
      `/resources/documents/${D_RUNBOOK}?tab=versions`,
      EDITOR_PERMISSIONS,
    );
    const calls = mockExportEndpoints({ disposition: null });
    await user.click(await screen.findByRole('button', { name: 'Open version 1' }));
    await user.click(await screen.findByRole('button', { name: 'Export version 1 to Markdown' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('Runbook ransomware.md');
    expect(calls[0]!.query).toEqual({ format: 'markdown', version: '1' });
    await user.click(screen.getByRole('button', { name: 'Print version 1 / PDF' }));
    expect(open).toHaveBeenCalledWith(
      `/resources/documents/${D_RUNBOOK}/print?version=1`,
      '_blank',
      'noopener',
    );
  });

  it('is in the context menu of a document row', async () => {
    const saved = stubDownloads();
    const { user } = renderResources('/resources', EDITOR_PERMISSIONS);
    const calls = mockExportEndpoints();
    const table = await screen.findByRole('table');
    const row = (await within(table).findByText('Runbook ransomware')).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(await screen.findByRole('menuitem', { name: 'Export to Markdown' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(calls[0]!.path).toBe(`/documents/${D_RUNBOOK}/export`);
  });

  it('tells a failed export with a toast', async () => {
    stubDownloads();
    const { user } = renderResources(`/resources/documents/${D_RUNBOOK}`, EDITOR_PERMISSIONS);
    mockExportEndpoints({ status: 404 });
    await user.click(await screen.findByRole('button', { name: 'More actions' }));
    await user.click(screen.getByRole('menuitem', { name: 'Export to Markdown' }));
    expect(await screen.findByText('Document not found.')).toBeInTheDocument();
  });
});

describe('export formats and single answers', () => {
  const answered = () => ({
    sessions: [makeSession({ id: 's1', title: 'Analisi del phishing' })],
    messages: {
      s1: [
        makeMessage({ id: 'm1' }),
        makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Answer' }),
      ],
    },
  });

  it('asks the server for DOCX and names the file after it', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessions/s1', { backend: answered() });
    const calls = mockExportEndpoints({ disposition: null });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('radio', { name: /DOCX/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    await waitFor(() => expect(saved[0]?.name).toBe('Analisi del phishing.docx'));
    expect(calls[0]!.query).toEqual({ format: 'docx', sources: 'true' });
  });

  it('opens the print page for PDF, with the sources option', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderSessions('/sessions/s1', { backend: answered() });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('radio', { name: /PDF/ }));
    await user.click(within(dialog).getByRole('checkbox', { name: /Include sources/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    expect(open).toHaveBeenCalledWith('/sessions/s1/print?sources=0', '_blank', 'noopener');
  });

  it.each([
    ['unsupported_format', 422, /export format/],
    ['export_too_large', 413, /too long/],
    ['message_not_found', 404, /message/i],
  ])('exports one answer from its button and says %s', async (code, status, text) => {
    const { user } = renderSessions('/sessions/s1', { backend: answered() });
    server.use(
      http.get('/api/v1/sessions/:id/messages/:message/export', () =>
        HttpResponse.json(errorBody(code), { status }),
      ),
    );
    await user.click(await screen.findByRole('button', { name: 'Export answer' }));
    const dialog = await screen.findByRole('dialog', { name: 'Export answer' });
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(text);
  });

  it('exports one answer from its context menu', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessions/s1', { backend: answered() });
    const paths: string[] = [];
    server.use(
      http.get('/api/v1/sessions/:id/messages/:message/export', ({ request }) => {
        paths.push(new URL(request.url).pathname);
        return new HttpResponse('# x\n');
      }),
    );
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('article', { name: 'Answer' }),
    });
    await user.click(screen.getByRole('menuitem', { name: 'Export answer…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Export answer' });
    await user.click(within(dialog).getByRole('button', { name: 'Export' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(paths).toEqual(['/api/v1/sessions/s1/messages/m2/export']);
  });

  it('prints only the answer and its question', async () => {
    renderSessions('/sessions/s1/print?answer=m4', {
      backend: {
        sessions: [makeSession({ id: 's1' })],
        messages: {
          s1: [
            makeMessage({ id: 'm1', content: 'Prima domanda' }),
            makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Prima risposta' }),
            makeMessage({ id: 'm3', seq: 3, content: 'Seconda domanda' }),
            makeMessage({ id: 'm4', seq: 4, role: 'assistant', content: 'Seconda risposta' }),
          ],
        },
      },
    });
    server.use(
      http.get('/api/v1/sessions/:id/export/meta', () => HttpResponse.json({ tlp: null })),
    );
    expect(await screen.findByText('Seconda domanda')).toBeInTheDocument();
    expect(screen.getByText('Seconda risposta')).toBeInTheDocument();
    expect(screen.queryByText('Prima domanda')).toBeNull();
  });
});

describe('export of a session with a withheld answer', () => {
  it('says that the file will be marked RED', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: chat() });
    server.use(
      http.get('/api/v1/sessions/:id/export/meta', () =>
        HttpResponse.json({ tlp: 'red', withheld: true }),
      ),
    );
    const dialog = await openExportDialog(user);
    expect(await within(dialog).findByText(/marked TLP:RED/)).toBeInTheDocument();
  });
});
