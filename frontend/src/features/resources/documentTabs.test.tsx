import { fireEvent, screen, waitFor, within } from '@testing-library/react';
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

const open = (id: string, tab: string) => `/resources/documents/${id}?tab=${tab}`;
const patches = (calls: { method: string; path: string; body: unknown }[]) =>
  calls.filter((c) => c.method === 'PATCH' && /^\/documents\//.test(c.path));

describe('metadata', () => {
  it('saves only what changed and states that it does not re-index', async () => {
    const { user, callsTo, state } = renderResources(open(D_RUNBOOK, 'meta'));
    const title = await screen.findByLabelText('Title');
    expect(screen.getByText(/does not reindex the document/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save metadata' })).toBeDisabled();
    await user.clear(title);
    await user.type(title, 'Runbook ransomware v2');
    await user.type(screen.getByLabelText('Tags'), 'urgente{Enter}');
    await chooseOption(user, screen.getByLabelText('TLP classification'), 'red');
    await user.click(screen.getByRole('button', { name: 'Save metadata' }));

    expect(await screen.findByText(/The document was not reindexed/)).toBeInTheDocument();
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
    await user.click(await screen.findByRole('button', { name: 'Remove ir' }));
    await user.click(screen.getByRole('button', { name: 'Save metadata' }));
    await waitFor(() => expect(patches(state.calls)).toHaveLength(1));
    expect(patches(state.calls)[0]!.body).toEqual({ tags: ['ransomware'] });
  });

  it('restricts the providers to a subset of the collection and marks the others with AT FIELD', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'meta'));
    await user.click(await screen.findByRole('radio', { name: /Limit to these providers/ }));
    const matrix = screen.getByRole('group', { name: 'Providers that can read the document' });
    expect(within(matrix).getAllByRole('checkbox')).toHaveLength(2);
    await user.click(within(matrix).getByRole('checkbox', { name: 'Locale (Ollama)' }));
    expect(within(matrix).getByText('AT FIELD')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save metadata' }));
    await waitFor(() => expect(patches(state.calls)).toHaveLength(1));
    expect(patches(state.calls)[0]!.body).toEqual({ allowed_providers: ['claude'] });
  });

  it('blocks a provider list that is not a subset of the new collection', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'meta'), undefined, ({ state: s }) => {
      s.documents.find((d) => d.id === D_RUNBOOK)!.allowed_providers = ['claude', 'local'];
    });
    const select = await screen.findByLabelText('Collection');
    await waitFor(() => expect(select).toHaveValue(C1));
    await chooseOption(user, select, 'Tecnologie');
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('only providers its collection also allows');
    expect(screen.getByRole('button', { name: 'Save metadata' })).toBeDisabled();
    await user.click(
      within(alert).getByRole('button', { name: 'Remove providers that are not allowed' }),
    );
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Save metadata' })).toBeEnabled();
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
    await screen.findByLabelText('Title');
    expect(
      screen.getByText(/Only the author or those who manage collections can extend/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /Use the collection list/ }));
    await user.click(screen.getByRole('button', { name: 'Save metadata' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'You cannot extend the document to providers that cannot read it today',
    );

    server.use(
      http.patch(`/api/v1/documents/${D_EDR}`, () =>
        HttpResponse.json(errorBody('allowed_providers_not_subset'), { status: 422 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Save metadata' }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(
        'A document can allow only providers its collection also allows',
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
    await screen.findByLabelText('Title');
    expect(
      screen.queryByText(/only the author or those who manage collections/i),
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: /Use the collection list/ }));
    await user.click(screen.getByRole('button', { name: 'Save metadata' }));
    await waitFor(() => expect(patches(state.calls)).toHaveLength(1));
    expect(patches(state.calls)[0]!.body).toEqual({ allowed_providers: null });
    expect(await screen.findByText(/The document was not reindexed/)).toBeInTheDocument();
  });

  it('asks for confirmation, with the effect written out, before sharing and before making personal', async () => {
    const { user, state } = renderResources(open(D_PERSONAL, 'meta'));
    await user.click(await screen.findByRole('button', { name: 'Share with the team' }));
    const share = await screen.findByRole('dialog', { name: 'Share the document?' });
    expect(share).toHaveTextContent('The whole team will be able to read it');
    await user.click(within(share).getByRole('button', { name: 'Cancel' }));
    expect(patches(state.calls)).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: 'Share with the team' }));
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Share' }),
    );
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_PERSONAL)!.visibility).toBe('shared'),
    );
    expect(patches(state.calls)[0]!.body).toEqual({ visibility: 'shared' });

    await user.click(await screen.findByRole('button', { name: 'Make personal' }));
    const dialog = await screen.findByRole('dialog', { name: 'Make the document personal?' });
    expect(dialog).toHaveTextContent('Only you will be able to read it');
    await user.click(within(dialog).getByRole('button', { name: 'Make personal' }));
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
    expect(await screen.findByRole('button', { name: 'Share with the team' })).toBeDisabled();
    expect(screen.getByText('Your role does not allow sharing documents.')).toBeInTheDocument();
    unmount();
    renderResources(open(D_EDR, 'meta'));
    await screen.findByLabelText('Title');
    expect(screen.queryByRole('button', { name: 'Make personal' })).not.toBeInTheDocument();
    expect(screen.getByText('Only the author can change the visibility.')).toBeInTheDocument();
  });
});

describe('versions', () => {
  it('lists versions with author, date, note and size, marks the current one and opens one read-only', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'versions'));
    const table = await screen.findByRole('table', { name: 'Document versions' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('2');
    expect(rows[0]).toHaveTextContent('current');
    expect(rows[0]).toHaveTextContent('You');
    expect(rows[0]).toHaveTextContent('no note');
    expect(rows[1]).toHaveTextContent('Prima stesura');
    expect(rows[1]).toHaveTextContent('Another team member');
    await user.click(within(table).getByRole('button', { name: 'Open version 1' }));
    const view = await screen.findByRole('region', { name: 'Version 1' });
    expect(within(view).getByText('Read only')).toBeInTheDocument();
    expect(await within(view).findByText(/Isolare l’host/)).toBeInTheDocument();
    expect(within(view).queryByRole('textbox')).not.toBeInTheDocument();
  });

  it('compares two versions with + and − markers and word marks, not by colour alone', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'versions'));
    const table = await screen.findByRole('table', { name: 'Document versions' });
    expect(screen.getByRole('button', { name: 'Compare the two selected' })).toBeDisabled();
    await user.click(
      within(table).getByRole('checkbox', { name: 'Select version 1 for comparison' }),
    );
    await user.click(
      within(table).getByRole('checkbox', { name: 'Select version 2 for comparison' }),
    );
    await user.click(screen.getByRole('button', { name: 'Compare the two selected' }));

    const compare = await screen.findByRole('region', {
      name: 'Differences between version 1 and 2',
    });
    const diff = await within(compare).findByRole('table', {
      name: 'Differences between v1 and v2',
    });
    expect(within(compare).getByRole('status')).toHaveTextContent('2 lines added, 1 lines removed');
    const rows = within(diff).getAllByRole('row');
    const removed = rows.find((r) => within(r).queryByText('Removed'))!;
    expect(removed).toHaveTextContent('−');
    expect(removed).toHaveTextContent('Isolare l’host');
    expect(removed.querySelector('del')).not.toBeNull();
    const added = rows.filter((r) => within(r).queryByText('Added'));
    expect(added).toHaveLength(2);
    expect(added[0]).toHaveTextContent('+');
    expect(added[0]!.querySelector('ins')).not.toBeNull();
    expect(added[1]).toHaveTextContent('Avvisare il CISO');
    expect(within(compare).getByText(/line added, − line removed/)).toBeInTheDocument();
  });

  it('reports identical versions', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'versions'), undefined, ({ state }) => {
      const v = state.versions[D_RUNBOOK]!;
      v[1]!.content = v[0]!.content;
    });
    const table = await screen.findByRole('table', { name: 'Document versions' });
    await user.click(within(table).getByRole('checkbox', { name: /version 1/ }));
    await user.click(within(table).getByRole('checkbox', { name: /version 2/ }));
    await user.click(screen.getByRole('button', { name: 'Compare the two selected' }));
    expect(await screen.findByText('The two versions are identical.')).toBeInTheDocument();
  });
});

describe('entities', () => {
  it('groups entities by type with occurrences and mono values, with a partial notice while indexing', async () => {
    renderResources(open(D_RUNBOOK, 'entities'), undefined, ({ state }) => {
      state.entityStatus = { partial: true, index_status: 'pending' };
    });
    const ip = await screen.findByRole('heading', { name: /IP addresses/ });
    const list = ip.closest('section')!;
    expect(within(list).getByRole('link', { name: '10.0.0.5' }).parentElement).toHaveClass('value');
    expect(within(list).getByText('3 occurrences')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /CVE/ })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /Domains/ }).closest('section')).toHaveTextContent(
      'manual',
    );
    expect(screen.getByRole('note')).toHaveTextContent('is not indexed yet');
    expect(screen.queryByRole('heading', { name: /Hashes/ })).not.toBeInTheDocument();
  });

  it('removes a wrong entity, then restores it from the removed list', async () => {
    const { user, state } = renderResources(open(D_RUNBOOK, 'entities'));
    await user.click(
      await screen.findByRole('button', { name: 'Remove 10.0.0.5 from the entities' }),
    );
    await waitFor(() =>
      expect(state.removedEntities[D_RUNBOOK]).toEqual([{ type: 'ip', value: '10.0.0.5' }]),
    );
    const removed = await screen.findByRole('heading', { name: 'Removed by hand' });
    expect(removed.closest('section')).toHaveTextContent('10.0.0.5');
    await user.click(screen.getByRole('button', { name: 'Restore 10.0.0.5' }));
    await waitFor(() =>
      expect(screen.queryByRole('heading', { name: 'Removed by hand' })).not.toBeInTheDocument(),
    );
    expect(
      await screen.findByRole('button', { name: 'Remove 10.0.0.5 from the entities' }),
    ).toBeInTheDocument();
  });

  it('adds a missing entity, undoes a manual one and reports an invalid value', async () => {
    const { user, state, callsTo } = renderResources(open(D_RUNBOOK, 'entities'));
    await screen.findByRole('heading', { name: /IP addresses/ });
    await user.type(screen.getByLabelText('Value'), 'non-un-ip');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The value is not valid');

    await user.clear(screen.getByLabelText('Value'));
    await user.type(screen.getByLabelText('Value'), '192.168.1.9');
    await user.click(screen.getByRole('button', { name: 'Add' }));
    await screen.findByText('192.168.1.9');
    expect(callsTo('POST', /overrides$/).at(-1)!.body).toEqual({
      type: 'ip',
      value: '192.168.1.9',
      action: 'add',
    });

    await user.click(screen.getByRole('button', { name: 'Undo addition of evil.example.com' }));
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
      await screen.findByRole('button', { name: 'Other documents with CVE-2024-3094' }),
    );
    const list = await screen.findByRole('list', {
      name: 'Documents that contain CVE-2024-3094',
    });
    expect(within(list).getByRole('link', { name: 'Guida EDR' })).toHaveAttribute(
      'href',
      `/resources/documents/${D_EDR}`,
    );
    expect(within(list).queryByText('Runbook ransomware')).not.toBeInTheDocument();
  });

  it('does not let a reader correct entities', async () => {
    renderResources(open(D_RUNBOOK, 'entities'), READER_ONLY);
    await screen.findByRole('heading', { name: /IP addresses/ });
    expect(screen.queryByRole('button', { name: /Remove 10\.0\.0\.5/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add' })).not.toBeInTheDocument();
    expect(
      screen.getByText('Your role does not allow you to correct entities.'),
    ).toBeInTheDocument();
  });
});

describe('entity and tag menus', () => {
  it('offers remove and the other documents on an entity row and on its chip', async () => {
    renderResources(open(D_RUNBOOK, 'entities'));
    const chip = await screen.findByRole('link', { name: '10.0.0.5' });
    fireEvent.contextMenu(chip.closest('li')!);
    let menu = await screen.findByRole('menu', { name: 'Entity actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Other documents' })).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Remove' })).toBeInTheDocument();
    fireEvent.keyDown(menu, { key: 'Escape' });
    fireEvent.contextMenu(chip);
    menu = await screen.findByRole('menu', { name: 'Entity actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Remove' })).toBeInTheDocument();
  });

  it('offers restore on a removed entity', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'entities'));
    await user.click(
      await screen.findByRole('button', { name: 'Remove 10.0.0.5 from the entities' }),
    );
    const restore = await screen.findByRole('button', { name: 'Restore 10.0.0.5' });
    fireEvent.contextMenu(restore.closest('li')!);
    await screen.findByRole('menu', { name: 'Removed by hand' });
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual(['Restore']);
  });

  it('offers remove on a tag chip', async () => {
    renderResources(open(D_RUNBOOK, 'meta'));
    const remove = await screen.findByRole('button', { name: 'Remove ir' });
    fireEvent.contextMenu(remove.closest('li')!);
    await screen.findByRole('menu');
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual(['Remove ir']);
  });
});
