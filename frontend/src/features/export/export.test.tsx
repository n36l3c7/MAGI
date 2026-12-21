import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { D_RUNBOOK, EDITOR_PERMISSIONS } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { mockExportEndpoints, stubDownloads } from '../../test/wave12';

afterEach(() => vi.restoreAllMocks());

const chat = () => ({
  sessions: [makeSession({ id: 's1', title: 'Analisi del phishing' })],
  messages: { s1: [makeMessage({ id: 'm1' })] },
});

async function openExportDialog(user: ReturnType<typeof renderSessions>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
  await user.click(screen.getByRole('menuitem', { name: 'Esporta in Markdown…' }));
  return screen.findByRole('dialog', { name: 'Esporta la sessione' });
}

describe('session export', () => {
  it('downloads the file with the server name and asks for the sources by default', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessioni/s1', { backend: chat() });
    const calls = mockExportEndpoints();
    const dialog = await openExportDialog(user);
    expect(within(dialog).getByRole('checkbox', { name: /Includi le fonti/ })).toBeChecked();
    await user.click(within(dialog).getByRole('button', { name: 'Esporta' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('esportazione-server.md');
    await expect(saved[0]!.text).resolves.toBe('# Esportazione\n');
    expect(calls).toEqual([
      { path: '/sessions/s1/export', query: { format: 'markdown', sources: 'true' } },
    ]);
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Esporta la sessione' })).not.toBeInTheDocument(),
    );
  });

  it('leaves the sources out when the option is off and falls back to <title>.md', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessioni/s1', { backend: chat() });
    const calls = mockExportEndpoints({ disposition: null });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('checkbox', { name: /Includi le fonti/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Esporta' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('Analisi del phishing.md');
    expect(calls[0]!.query).toEqual({ format: 'markdown', sources: 'false' });
  });

  it('reads an UTF-8 name of the Content-Disposition header', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessioni/s1', { backend: chat() });
    mockExportEndpoints({ disposition: "attachment; filename*=UTF-8''Sessione%20%C3%A8.md" });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Esporta' }));
    await waitFor(() => expect(saved[0]?.name).toBe('Sessione è.md'));
  });

  it('shows a failed export in the dialog and keeps it open', async () => {
    const saved = stubDownloads();
    const { user } = renderSessions('/sessioni/s1', { backend: chat() });
    mockExportEndpoints({ status: 404 });
    const dialog = await openExportDialog(user);
    await user.click(within(dialog).getByRole('button', { name: 'Esporta' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(/non trovato/);
    expect(saved).toHaveLength(0);
  });

  it('opens the print page in a new tab from the menu', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderSessions('/sessioni/s1', { backend: chat() });
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await user.click(screen.getByRole('menuitem', { name: 'Stampa / PDF' }));
    expect(open).toHaveBeenCalledWith('/sessioni/s1/stampa', '_blank', 'noopener');
  });

  it('is offered by the context menu of a list row, also on a session of someone else', async () => {
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderSessions('/sessioni', {
      backend: {
        sessions: [
          makeSession({
            id: 's2',
            title: 'Incidente DNS',
            owned: false,
            owner_display_name: 'Bruno Verdi',
            visibility: 'shared',
          }),
        ],
      },
    });
    const table = await screen.findByRole('table');
    const row = (await within(table).findByRole('link', { name: 'Incidente DNS' })).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.getAllByRole('menuitem').map((item) => item.textContent)).toEqual([
      'ApriInvio',
      'Esporta in Markdown…',
      'Stampa / PDF',
    ]);
    await user.click(screen.getByRole('menuitem', { name: 'Stampa / PDF' }));
    expect(open).toHaveBeenCalledWith('/sessioni/s2/stampa', '_blank', 'noopener');
  });

  it('is in the palette while a session is open, and only then', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: chat() });
    await screen.findByRole('heading', { name: 'Analisi del phishing', level: 1 });
    await user.keyboard('{Control>}k{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Comandi' });
    await user.click(await within(palette).findByRole('option', { name: /Esporta la sessione/ }));
    expect(await screen.findByRole('dialog', { name: 'Esporta la sessione' })).toBeInTheDocument();
  });

  it('is not in the palette on the list', async () => {
    const { user } = renderSessions('/sessioni', { backend: chat() });
    await screen.findByRole('table');
    await user.keyboard('{Control>}k{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Comandi' });
    expect(within(palette).queryByRole('option', { name: /Esporta la sessione/ })).toBeNull();
  });
});

describe('document export', () => {
  it('exports the current text from the page menu, without a version', async () => {
    const saved = stubDownloads();
    const { user } = renderResources(`/risorse/documenti/${D_RUNBOOK}`, EDITOR_PERMISSIONS);
    const calls = mockExportEndpoints({ disposition: 'attachment; filename="runbook.md"' });
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await user.click(screen.getByRole('menuitem', { name: 'Esporta in Markdown' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('runbook.md');
    expect(calls).toEqual([
      { path: `/documents/${D_RUNBOOK}/export`, query: { format: 'markdown' } },
    ]);
    expect(await screen.findByText('Esportazione scaricata.')).toBeInTheDocument();
  });

  it('exports the version being viewed, with its number, and prints it', async () => {
    const saved = stubDownloads();
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { user } = renderResources(
      `/risorse/documenti/${D_RUNBOOK}?tab=versions`,
      EDITOR_PERMISSIONS,
    );
    const calls = mockExportEndpoints({ disposition: null });
    await user.click(await screen.findByRole('button', { name: 'Apri la versione 1' }));
    await user.click(
      await screen.findByRole('button', { name: 'Esporta la versione 1 in Markdown' }),
    );
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]!.name).toBe('Runbook ransomware.md');
    expect(calls[0]!.query).toEqual({ format: 'markdown', version: '1' });
    await user.click(screen.getByRole('button', { name: 'Stampa la versione 1 / PDF' }));
    expect(open).toHaveBeenCalledWith(
      `/risorse/documenti/${D_RUNBOOK}/stampa?version=1`,
      '_blank',
      'noopener',
    );
  });

  it('is in the context menu of a document row', async () => {
    const saved = stubDownloads();
    const { user } = renderResources('/risorse', EDITOR_PERMISSIONS);
    const calls = mockExportEndpoints();
    const table = await screen.findByRole('table');
    const row = (await within(table).findByText('Runbook ransomware')).closest('tr')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    await user.click(await screen.findByRole('menuitem', { name: 'Esporta in Markdown' }));
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(calls[0]!.path).toBe(`/documents/${D_RUNBOOK}/export`);
  });

  it('tells a failed export with a toast', async () => {
    stubDownloads();
    const { user } = renderResources(`/risorse/documenti/${D_RUNBOOK}`, EDITOR_PERMISSIONS);
    mockExportEndpoints({ status: 404 });
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    await user.click(screen.getByRole('menuitem', { name: 'Esporta in Markdown' }));
    expect(await screen.findByText('Documento non trovato.')).toBeInTheDocument();
  });
});
