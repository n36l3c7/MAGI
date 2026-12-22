import type { UserEvent } from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  BRUNO,
  D_EDR,
  D_MANUAL,
  D_RUNBOOK,
  EDITOR_PERMISSIONS,
  READER_ONLY,
} from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { server } from '../../test/server';

const open = (id: string, tab?: string) => `/risorse/documenti/${id}${tab ? `?tab=${tab}` : ''}`;
const editor = () => screen.findByLabelText('Testo in Markdown');
const TRASHED = 'd5555555-5555-4555-8555-555555555555';

const goToList = (user: UserEvent) =>
  user.click(
    within(screen.getByRole('navigation', { name: 'Percorso' })).getByRole('link', {
      name: 'Risorse',
    }),
  );

/** Opens the overflow menu of the document page and chooses a row. */
async function chooseFromMenu(user: UserEvent, item: string) {
  await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
  await user.click(screen.getByRole('menuitem', { name: new RegExp(`^${item}`) }));
}

/** A reader (or a deleted document) is offered export and print, and nothing else. */
async function expectOnlyExportActions(user: UserEvent) {
  await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
  expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
    'Esporta in Markdown',
    'Stampa / PDF',
  ]);
  await user.keyboard('{Escape}');
}

describe('document view', () => {
  it('shows the title, the badges and the rendered content', async () => {
    renderResources(open(D_RUNBOOK));
    expect(
      await screen.findByRole('heading', { name: 'Runbook ransomware', level: 1 }),
    ).toBeInTheDocument();
    const badges = screen.getByRole('list', { name: 'Proprietà del documento' });
    expect(within(badges).getByText('Runbook')).toBeInTheDocument();
    expect(within(badges).getByText('TLP:AMBER')).toBeInTheDocument();
    expect(within(badges).getByText('Condiviso')).toBeInTheDocument();
    // The rail carries the metadata, the AT FIELD list and the indexing state.
    const rail = screen.getByRole('region', { name: 'Metadati' });
    expect(within(rail).getByText('Indicizzato')).toBeInTheDocument();
    expect(within(rail).getByText('Incident response')).toBeInTheDocument();
    const atField = screen.getByRole('region', { name: 'AT FIELD' });
    expect(within(atField).getAllByText(/^(ammesso|escluso)$/).length).toBeGreaterThan(0);
    expect(within(badges).queryByText('Testo modificato')).not.toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Ransomware', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual([
      'Contenuto',
      'Modifica',
      'Metadati',
      'Versioni',
      'Entità',
      'Commenti',
    ]);
  });

  it('offers the original of an imported document and says the text was modified', async () => {
    renderResources(open(D_MANUAL));
    const link = await screen.findByRole('link', { name: 'Scarica il file originale' });
    expect(link).toHaveAttribute('href', `/api/v1/documents/${D_MANUAL}/original`);
    expect(screen.getByText('Testo modificato')).toBeInTheDocument();
    expect(screen.getByText(/dopo l’importazione/)).toBeInTheDocument();
  });

  it('shows the import note of a document without extractable text', async () => {
    renderResources(open(D_MANUAL), undefined, ({ state }) => {
      const doc = state.documents.find((d) => d.id === D_MANUAL)!;
      doc.import_note = 'No extractable text was found';
      doc.content = '';
    });
    expect(await screen.findByText(/non è stato trovato testo estraibile/)).toBeInTheDocument();
    expect(screen.getByText('Il documento è vuoto.')).toBeInTheDocument();
  });

  it('shows a neutral not-found message for a missing document and for a hidden one', async () => {
    const first = renderResources(open('00000000-0000-4000-8000-000000000000'));
    expect(
      await screen.findByRole('heading', { name: 'Documento non trovato' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Il documento non esiste o non è disponibile per te.'),
    ).toBeInTheDocument();
    first.unmount();
    // Someone else's personal document: the same words, nothing hints that it exists.
    const hidden = 'd9999999-9999-4999-8999-999999999999';
    renderResources(open(hidden), undefined, ({ state }) => {
      state.documents.push({
        ...state.documents[0]!,
        id: hidden,
        title: 'Segreto di Bruno',
        author_id: BRUNO,
        owned: false,
        visibility: 'personal',
      });
    });
    expect(
      await screen.findByRole('heading', { name: 'Documento non trovato' }),
    ).toBeInTheDocument();
    expect(screen.queryByText('Segreto di Bruno')).not.toBeInTheDocument();
  });

  it('renders untrusted content inert: no HTML, no script, no javascript: link, no image', async () => {
    renderResources(open(D_RUNBOOK), undefined, ({ state }) => {
      state.documents.find((d) => d.id === D_RUNBOOK)!.content = [
        '<script>window.__pwned = 1</script>',
        '<img src="https://evil.test/x.png" onerror="window.__pwned = 2">',
        '',
        '[clicca qui](javascript:window.__pwned=3)',
        '',
        '![logo](https://evil.test/pixel.png)',
      ].join('\n');
    });
    const tab = await screen.findByRole('tabpanel');
    await within(tab).findByText(/window\.__pwned = 1/);
    expect(tab.querySelector('script')).toBeNull();
    expect(tab.querySelector('img')).toBeNull();
    expect(tab.textContent).toContain('<img src="https://evil.test/x.png"');
    expect(tab.querySelector('a[href^="javascript"]')).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
  });
});

describe('editor', () => {
  it('saves a new version with a note and says re-indexing is pending', async () => {
    const { user, state, callsTo } = renderResources(open(D_RUNBOOK, 'edit'));
    const area = await editor();
    await user.type(area, ' Nuova riga.');
    // Live preview beside the source.
    const preview = screen.getByRole('region', { name: 'Anteprima' });
    expect(within(preview).getByText(/Nuova riga\./)).toBeInTheDocument();
    await user.type(screen.getByLabelText(/Nota della versione/), 'Aggiunta riga');
    await user.click(screen.getByRole('button', { name: 'Salva una nuova versione' }));

    expect(await screen.findByText(/Salvato come versione 3/)).toHaveTextContent('reindicizzato');
    const put = callsTo('PUT', /\/content$/)[0]!;
    expect(put.body).toMatchObject({ note: 'Aggiunta riga' });
    expect((put.body as { content: string }).content).toContain('Nuova riga.');
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.index_status).toBe('pending');
    expect(screen.getByRole('button', { name: 'Salva una nuova versione' })).toBeDisabled();
  });

  it('says no new version was created when the content is identical', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'edit'));
    server.use(
      http.put(`/api/v1/documents/${D_RUNBOOK}/content`, () =>
        HttpResponse.json({ created: false, version_number: 1, document: {} }),
      ),
    );
    await user.type(await editor(), ' ');
    await user.click(screen.getByRole('button', { name: 'Salva una nuova versione' }));
    expect(
      await screen.findByText('Nessuna nuova versione: il contenuto è identico alla versione 1.'),
    ).toBeInTheDocument();
  });

  it('shows validation and permission errors inline and keeps the text', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'edit'));
    server.use(
      http.put(`/api/v1/documents/${D_RUNBOOK}/content`, () =>
        HttpResponse.json(
          { detail: [{ loc: ['body', 'content'], msg: 'too long', type: 'string_too_long' }] },
          { status: 422 },
        ),
      ),
    );
    await user.type(await editor(), ' extra');
    await user.click(screen.getByRole('button', { name: 'Salva una nuova versione' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('I dati inseriti non sono validi');
    expect(((await editor()) as HTMLTextAreaElement).value).toContain('extra');

    server.use(
      http.put(`/api/v1/documents/${D_RUNBOOK}/content`, () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Salva una nuova versione' }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('Non hai i permessi per questa azione.'),
    );
  });

  it('applies toolbar syntax to the text', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'edit'));
    const area = (await editor()) as HTMLTextAreaElement;
    const toolbar = screen.getByRole('toolbar', { name: 'Formattazione Markdown' });
    await user.click(within(toolbar).getByRole('button', { name: 'Grassetto' }));
    expect(area.value).toContain('**testo**');
    await user.click(within(toolbar).getByRole('button', { name: 'Elenco puntato' }));
    expect(area.value).toMatch(/^- /m);
  });

  it('asks before leaving with unsaved changes, and lets the user stay or leave', async () => {
    const { user, router } = renderResources(open(D_RUNBOOK, 'edit'));
    await user.type(await editor(), ' modifica');
    expect(screen.getByRole('tab', { name: 'Modifica (non salvato)' })).toBeInTheDocument();
    await goToList(user);
    const dialog = await screen.findByRole('dialog', { name: 'Modifiche non salvate' });
    await user.click(within(dialog).getByRole('button', { name: 'Resta qui' }));
    expect(router.state.location.pathname).toBe(`/risorse/documenti/${D_RUNBOOK}`);
    expect(((await editor()) as HTMLTextAreaElement).value).toContain('modifica');

    await goToList(user);
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Esci senza salvare' }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
  });

  it('keeps the draft when switching tab and does not ask once it is discarded', async () => {
    const { user, router } = renderResources(open(D_RUNBOOK, 'edit'));
    await user.type(await editor(), ' bozza');
    await user.click(screen.getByRole('tab', { name: /Versioni/ }));
    await user.click(screen.getByRole('tab', { name: /Modifica/ }));
    expect(((await editor()) as HTMLTextAreaElement).value).toContain('bozza');
    await user.click(screen.getByRole('button', { name: 'Scarta le modifiche' }));
    await goToList(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('warns that editing an imported document keeps the original intact', async () => {
    renderResources(open(D_MANUAL, 'edit'));
    expect(await screen.findByText(/il file originale resta intatto/i)).toBeInTheDocument();
  });
});

describe('actions and permissions', () => {
  it('re-indexes a document', async () => {
    const { user, callsTo } = renderResources(open(D_RUNBOOK));
    await chooseFromMenu(user, 'Reindicizza');
    await waitFor(() => expect(callsTo('POST', /reindex$/)).toHaveLength(1));
    expect(await screen.findByText('Reindicizzazione richiesta.')).toBeInTheDocument();
  });

  it('deletes a document after confirmation and lands in the trash', async () => {
    const { user, state, router } = renderResources(open(D_RUNBOOK));
    await chooseFromMenu(user, 'Elimina');
    const dialog = await screen.findByRole('dialog', { name: 'Eliminare il documento?' });
    expect(dialog).toHaveTextContent('resta consultabile dalle sessioni che lo hanno citato');
    await user.click(within(dialog).getByRole('button', { name: 'Elimina' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/risorse/cestino'));
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.deleted_at).not.toBeNull();
    const trash = await screen.findByRole('table', { name: 'Documenti eliminati' });
    expect(await within(trash).findByText('Runbook ransomware')).toBeInTheDocument();
  });

  it('shows a deleted document as such and restores it', async () => {
    const { user, state } = renderResources(open(TRASHED));
    const badges = await screen.findByRole('list', { name: 'Proprietà del documento' });
    expect(within(badges).getByText('Eliminato')).toBeInTheDocument();
    await expectOnlyExportActions(user);
    await user.click(screen.getByRole('button', { name: 'Ripristina' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === TRASHED)!.deleted_at).toBeNull(),
    );
  });

  it('a reader sees no edit actions and read-only tabs', async () => {
    const { user } = renderResources(open(D_EDR), READER_ONLY);
    await screen.findByRole('heading', { name: 'Guida EDR', level: 1 });
    await expectOnlyExportActions(user);
    expect(screen.queryByRole('button', { name: 'Modifica' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Modifica' }));
    expect(await screen.findByText(/Non puoi modificare il contenuto/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Testo in Markdown')).not.toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Metadati' }));
    expect(await screen.findByText(/puoi solo leggere i metadati/)).toBeInTheDocument();
    expect(screen.getByLabelText('Titolo')).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Salva i metadati' })).not.toBeInTheDocument();
  });

  it('writing only your own documents does not allow editing a shared one of someone else; an editor can', async () => {
    const { unmount, user: writer } = renderResources(open(D_EDR), [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    await screen.findByRole('heading', { name: 'Guida EDR', level: 1 });
    await expectOnlyExportActions(writer);
    expect(screen.queryByRole('button', { name: 'Modifica' })).not.toBeInTheDocument();
    unmount();
    const { user } = renderResources(open(D_EDR), EDITOR_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'Altre azioni' }));
    expect(screen.getByRole('menuitem', { name: /^Elimina/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Reindicizza' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: 'Modifica' })).toBeInTheDocument();
  });

  it('shows a 403 from the server on a delete inside the dialog', async () => {
    const { user } = renderResources(open(D_RUNBOOK));
    server.use(
      http.delete(`/api/v1/documents/${D_RUNBOOK}`, () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    await chooseFromMenu(user, 'Elimina');
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Elimina' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Non hai i permessi');
  });
});
