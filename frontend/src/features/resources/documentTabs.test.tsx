import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  C1,
  D_EDR,
  D_PERSONAL,
  D_RUNBOOK,
  EDITOR_PERMISSIONS,
  MANAGER_PERMISSIONS,
  READER_ONLY,
} from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { server } from '../../test/server';
import { chooseOption } from '../../test/select';

const open = (id: string, tab: string) => `/risorse/documenti/${id}?tab=${tab}`;
const patches = (calls: { method: string; path: string; body: unknown }[]) =>
  calls.filter((c) => c.method === 'PATCH' && /^\/documents\//.test(c.path));

describe('metadata', () => {
  it('saves only what changed and states that it does not re-index', async () => {
    const { user, callsTo, state } = renderResources(open(D_RUNBOOK, 'meta'));
    const title = await screen.findByLabelText('Titolo');
    expect(screen.getByText(/non reindicizza il documento/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Salva i metadati' })).toBeDisabled();
    await user.clear(title);
    await user.type(title, 'Runbook ransomware v2');
    await user.type(screen.getByLabelText('Tag'), 'urgente{Enter}');
    await chooseOption(user, screen.getByLabelText('Classificazione TLP'), 'red');
    await user.click(screen.getByRole('button', { name: 'Salva i metadati' }));

    expect(await screen.findByText(/Il documento non è stato reindicizzato/)).toBeInTheDocument();
    expect(patches(state.calls)[0]!.body).toEqual({
      title: 'Runbook ransomware v2',
      tlp: 'red',
      tags: ['ir', 'ransomware', 'urgente'],
    });
    expect(callsTo('PUT', /content/)).toHaveLength(0);
    expect(callsTo('POST', /reindex/)).toHaveLength(0);
    expect(state.versions[D_RUNBOOK]).toHaveLength(2);
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.title).toBe('Runbook ransomware v2');
  });

  it('removes a tag with its own button', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'meta'));
    await user.click(await screen.findByRole('button', { name: 'Rimuovi ir' }));
    await user.click(screen.getByRole('button', { name: 'Salva i metadati' }));
    await waitFor(() => expect(patches(state.calls)).toHaveLength(1));
    expect(patches(state.calls)[0]!.body).toEqual({ tags: ['ransomware'] });
  });

  it('restricts the providers to a subset of the collection and marks the others with AT FIELD', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'meta'));
    await user.click(await screen.findByRole('radio', { name: /Limita a questi provider/ }));
    const matrix = screen.getByRole('group', { name: 'Provider che possono leggere il documento' });
    expect(within(matrix).getAllByRole('checkbox')).toHaveLength(2);
    await user.click(within(matrix).getByRole('checkbox', { name: 'Locale (Ollama)' }));
    expect(within(matrix).getByText('AT FIELD')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Salva i metadati' }));
    await waitFor(() => expect(patches(state.calls)).toHaveLength(1));
    expect(patches(state.calls)[0]!.body).toEqual({ allowed_providers: ['claude'] });
  });

  it('blocks a provider list that is not a subset of the new collection', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'meta'), undefined, ({ state: s }) => {
      s.documents.find((d) => d.id === D_RUNBOOK)!.allowed_providers = ['claude', 'local'];
    });
    const select = await screen.findByLabelText('Collezione');
    await waitFor(() => expect(select).toHaveValue(C1));
    await chooseOption(user, select, 'Tecnologie');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('solo provider ammessi anche dalla sua collezione');
    expect(screen.getByRole('button', { name: 'Salva i metadati' })).toBeDisabled();
    await user.click(within(alert).getByRole('button', { name: 'Togli i provider non ammessi' }));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Salva i metadati' })).toBeEnabled();
    expect(patches(state.calls)).toHaveLength(0);
  });

  it('explains the server refusals: widening (403) and not a subset (422)', async () => {
    // A shared document of someone else, limited to Claude: an editor who is neither the
    // author nor a collection manager cannot open it to more providers.
    const { user } = renderResources(open(D_EDR, 'meta'), EDITOR_PERMISSIONS, ({ state }) => {
      const doc = state.documents.find((d) => d.id === D_EDR)!;
      doc.collection_id = C1;
      doc.allowed_providers = ['claude'];
    });
    await screen.findByLabelText('Titolo');
    expect(
      screen.getByText(/Solo l’autore o chi gestisce le collezioni può estendere/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /Usa l’elenco della collezione/ }));
    await user.click(screen.getByRole('button', { name: 'Salva i metadati' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Non puoi estendere il documento a provider che oggi non lo leggono',
    );

    server.use(
      http.patch(`/api/v1/documents/${D_EDR}`, () =>
        HttpResponse.json(errorBody('allowed_providers_not_subset'), { status: 422 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Salva i metadati' }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Un documento può ammettere solo provider ammessi anche dalla sua collezione',
      ),
    );
  });

  it('lets a collection manager widen the providers of someone else’s document', async () => {
    const { user, state } = renderResources(
      open(D_EDR, 'meta'),
      MANAGER_PERMISSIONS,
      ({ state: s }) => {
        const doc = s.documents.find((d) => d.id === D_EDR)!;
        doc.collection_id = C1;
        doc.allowed_providers = ['claude'];
      },
    );
    await screen.findByLabelText('Titolo');
    expect(
      screen.queryByText(/Solo l’autore o chi gestisce le collezioni/),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /Usa l’elenco della collezione/ }));
    await user.click(screen.getByRole('button', { name: 'Salva i metadati' }));
    await waitFor(() => expect(patches(state.calls)).toHaveLength(1));
    expect(patches(state.calls)[0]!.body).toEqual({ allowed_providers: null });
    expect(await screen.findByText(/Il documento non è stato reindicizzato/)).toBeInTheDocument();
  });

  it('asks for confirmation, with the effect written out, before sharing and before making personal', async () => {
    const { user, state } = renderResources(open(D_PERSONAL, 'meta'));
    await user.click(await screen.findByRole('button', { name: 'Condividi con il team' }));
    const share = await screen.findByRole('dialog', { name: 'Condividere il documento?' });
    expect(share).toHaveTextContent('Tutto il team potrà leggerlo');
    await user.click(within(share).getByRole('button', { name: 'Annulla' }));
    expect(patches(state.calls)).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: 'Condividi con il team' }));
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Condividi' }),
    );
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_PERSONAL)!.visibility).toBe('shared'),
    );
    expect(patches(state.calls)[0]!.body).toEqual({ visibility: 'shared' });

    await user.click(await screen.findByRole('button', { name: 'Rendi personale' }));
    const dialog = await screen.findByRole('dialog', { name: 'Rendere personale il documento?' });
    expect(dialog).toHaveTextContent('Solo tu potrai leggerlo');
    await user.click(within(dialog).getByRole('button', { name: 'Rendi personale' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_PERSONAL)!.visibility).toBe('personal'),
    );
  });

  it('disables sharing without documents.share_own and explains why; only the author changes visibility', async () => {
    const { unmount } = renderResources(open(D_PERSONAL, 'meta'), [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    expect(await screen.findByRole('button', { name: 'Condividi con il team' })).toBeDisabled();
    expect(
      screen.getByText('Il tuo ruolo non permette di condividere documenti.'),
    ).toBeInTheDocument();
    unmount();
    renderResources(open(D_EDR, 'meta'));
    await screen.findByLabelText('Titolo');
    expect(screen.queryByRole('button', { name: 'Rendi personale' })).not.toBeInTheDocument();
    expect(screen.getByText('Solo l’autore può cambiare la visibilità.')).toBeInTheDocument();
  });
});

describe('versions', () => {
  it('lists versions with author, date, note and size, marks the current one and opens one read-only', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'versions'));
    const table = await screen.findByRole('table', { name: 'Versioni del documento' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('2');
    expect(rows[0]).toHaveTextContent('attuale');
    expect(rows[0]).toHaveTextContent('Tu');
    expect(rows[0]).toHaveTextContent('nessuna nota');
    expect(rows[1]).toHaveTextContent('Prima stesura');
    expect(rows[1]).toHaveTextContent('Un altro membro del team');
    await user.click(within(table).getByRole('button', { name: 'Apri la versione 1' }));
    const view = await screen.findByRole('region', { name: 'Versione 1' });
    expect(within(view).getByText('Sola lettura')).toBeInTheDocument();
    expect(await within(view).findByText(/Isolare l’host/)).toBeInTheDocument();
    expect(within(view).queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('compares two versions with + and − markers and word marks, not by colour alone', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'versions'));
    const table = await screen.findByRole('table', { name: 'Versioni del documento' });
    expect(screen.getByRole('button', { name: 'Confronta le due selezionate' })).toBeDisabled();
    await user.click(
      within(table).getByRole('checkbox', { name: 'Seleziona la versione 1 per il confronto' }),
    );
    await user.click(
      within(table).getByRole('checkbox', { name: 'Seleziona la versione 2 per il confronto' }),
    );
    await user.click(screen.getByRole('button', { name: 'Confronta le due selezionate' }));

    const compare = await screen.findByRole('region', {
      name: 'Differenze tra la versione 1 e la 2',
    });
    const diff = await within(compare).findByRole('table', { name: 'Differenze tra v1 e v2' });
    expect(within(compare).getByRole('status')).toHaveTextContent(
      '2 righe aggiunte, 1 righe rimosse',
    );
    const rows = within(diff).getAllByRole('row');
    const removed = rows.find((r) => within(r).queryByText('Rimossa'))!;
    expect(removed).toHaveTextContent('−');
    expect(removed).toHaveTextContent('Isolare l’host');
    expect(removed.querySelector('del')).not.toBeNull();
    const added = rows.filter((r) => within(r).queryByText('Aggiunta'));
    expect(added).toHaveLength(2);
    expect(added[0]).toHaveTextContent('+');
    expect(added[0]!.querySelector('ins')).not.toBeNull();
    expect(added[1]).toHaveTextContent('Avvisare il CISO');
    expect(within(compare).getByText(/riga aggiunta, − riga rimossa/)).toBeInTheDocument();
  });

  it('reports identical versions', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'versions'), undefined, ({ state }) => {
      const v = state.versions[D_RUNBOOK]!;
      v[1]!.content = v[0]!.content;
    });
    const table = await screen.findByRole('table', { name: 'Versioni del documento' });
    await user.click(within(table).getByRole('checkbox', { name: /versione 1/ }));
    await user.click(within(table).getByRole('checkbox', { name: /versione 2/ }));
    await user.click(screen.getByRole('button', { name: 'Confronta le due selezionate' }));
    expect(await screen.findByText('Le due versioni sono identiche.')).toBeInTheDocument();
  });
});

describe('entities', () => {
  it('groups entities by type with occurrences and mono values, with a partial notice while indexing', async () => {
    renderResources(open(D_RUNBOOK, 'entities'), undefined, ({ state }) => {
      state.entityStatus = { partial: true, index_status: 'pending' };
    });
    const ip = await screen.findByRole('heading', { name: /Indirizzi IP/ });
    const list = ip.closest('section')!;
    expect(within(list).getByRole('link', { name: '10.0.0.5' }).parentElement).toHaveClass('value');
    expect(within(list).getByText('3 occorrenze')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /CVE/ })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /Domini/ }).closest('section')).toHaveTextContent(
      'manuale',
    );
    expect(screen.getByRole('note')).toHaveTextContent('non è ancora indicizzato');
    expect(screen.queryByRole('heading', { name: /Hash/ })).not.toBeInTheDocument();
  });

  it('removes a wrong entity, then restores it from the removed list', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'entities'));
    await user.click(await screen.findByRole('button', { name: 'Rimuovi 10.0.0.5 dalle entità' }));
    await waitFor(() =>
      expect(state.removedEntities[D_RUNBOOK]).toEqual([{ type: 'ip', value: '10.0.0.5' }]),
    );
    const removed = await screen.findByRole('heading', { name: 'Rimosse a mano' });
    expect(removed.closest('section')).toHaveTextContent('10.0.0.5');
    await user.click(screen.getByRole('button', { name: 'Ripristina 10.0.0.5' }));
    await waitFor(() =>
      expect(screen.queryByRole('heading', { name: 'Rimosse a mano' })).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByRole('button', { name: 'Rimuovi 10.0.0.5 dalle entità' }),
    ).toBeInTheDocument();
  });

  it('adds a missing entity, undoes a manual one and reports an invalid value', async () => {
    const { user, state, callsTo } = renderResources(open(D_RUNBOOK, 'entities'));
    await screen.findByRole('heading', { name: /Indirizzi IP/ });
    await user.type(screen.getByLabelText('Valore'), 'non-un-ip');
    await user.click(screen.getByRole('button', { name: 'Aggiungi' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Il valore non è valido');

    await user.clear(screen.getByLabelText('Valore'));
    await user.type(screen.getByLabelText('Valore'), '192.168.1.9');
    await user.click(screen.getByRole('button', { name: 'Aggiungi' }));
    await screen.findByText('192.168.1.9');
    expect(callsTo('POST', /overrides$/).at(-1)!.body).toEqual({
      type: 'ip',
      value: '192.168.1.9',
      action: 'add',
    });

    await user.click(
      screen.getByRole('button', { name: 'Annulla l’aggiunta di evil.example.com' }),
    );
    await waitFor(() =>
      expect(state.entities[D_RUNBOOK]!.some((e) => e.value === 'evil.example.com')).toBe(false),
    );
    expect(callsTo('DELETE', /overrides$/)[0]!.query).toEqual({
      type: 'domain',
      value: 'evil.example.com',
    });
  });

  it('lists the other documents with the same entity', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'entities'));
    await user.click(
      await screen.findByRole('button', { name: 'Altri documenti con CVE-2024-3094' }),
    );
    const list = await screen.findByRole('list', {
      name: 'Documenti che contengono CVE-2024-3094',
    });
    expect(within(list).getByRole('link', { name: 'Guida EDR' })).toHaveAttribute(
      'href',
      `/risorse/documenti/${D_EDR}`,
    );
    expect(within(list).queryByText('Runbook ransomware')).not.toBeInTheDocument();
  });

  it('does not let a reader correct entities', async () => {
    renderResources(open(D_RUNBOOK, 'entities'), READER_ONLY);
    await screen.findByRole('heading', { name: /Indirizzi IP/ });
    expect(screen.queryByRole('button', { name: /Rimuovi 10\.0\.0\.5/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Aggiungi' })).not.toBeInTheDocument();
    expect(screen.getByText('Con il tuo ruolo non puoi correggere le entità.')).toBeInTheDocument();
  });
});
