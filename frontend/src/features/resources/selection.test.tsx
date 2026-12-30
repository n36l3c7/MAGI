import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { errorBody } from '../../test/fixtures';
import {
  C1,
  D_EDR,
  D_MANUAL,
  D_RUNBOOK,
  READER_ONLY,
  makeDocument,
} from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';

const box = (title: string) => screen.getByRole('checkbox', { name: `Select "${title}"` });
const header = () =>
  screen.getByRole<HTMLInputElement>('checkbox', { name: 'Select all documents on this page' });
const bar = () => within(screen.getByRole('region', { name: 'Selected documents' }));
const rowOf = (title: string) => screen.getByRole('link', { name: title }).closest('tr')!;
const loaded = () => screen.findByRole('link', { name: 'Runbook ransomware' });

describe('selecting documents', () => {
  it('toggles, selects a range, the page, and clears', async () => {
    const { user, router } = renderResources();
    await loaded();
    await user.click(box('Runbook ransomware'));
    expect(bar().getByText('1 selected')).toBeInTheDocument();
    expect(header().indeterminate).toBe(true);
    expect(rowOf('Runbook ransomware')).toHaveAttribute('aria-selected', 'true');

    await user.keyboard('{Shift>}');
    await user.click(box('Appunti personali'));
    await user.keyboard('{/Shift}');
    expect(bar().getByText('3 selected')).toBeInTheDocument();
    expect(box('Manuale firewall')).toBeChecked();

    await user.keyboard('{Escape}');
    expect(box('Manuale firewall')).not.toBeChecked();

    await user.click(header());
    expect(bar().getByText('4 selected')).toBeInTheDocument();
    await user.click(header());
    expect(bar().queryByText(/selected$/)).not.toBeInTheDocument();

    rowOf('Guida EDR').focus();
    await user.keyboard(' ');
    expect(box('Guida EDR')).toBeChecked();
    await user.keyboard('{Control>}a{/Control}');
    expect(bar().getByText('4 selected')).toBeInTheDocument();
    await user.click(bar().getByRole('button', { name: 'Clear selection' }));

    await user.keyboard('{Control>}');
    await user.click(rowOf('Guida EDR'));
    await user.keyboard('{/Control}');
    expect(box('Guida EDR')).toBeChecked();
    expect(router.state.location.pathname).toBe('/resources');
  });

  it('keeps the selection while sorting and drops it in another collection', async () => {
    const { user } = renderResources();
    await loaded();
    await user.click(box('Guida EDR'));
    await user.click(screen.getByRole('button', { name: /^Sort by Title/ }));
    await waitFor(() => expect(box('Guida EDR')).toBeChecked());
    const nav = screen.getByRole('navigation', { name: 'Collections' });
    await user.click(await within(nav).findByRole('link', { name: /Incident response/ }));
    await waitFor(() => expect(bar().queryByText('1 selected')).not.toBeInTheDocument());
  });
});

describe('acting on the selection', () => {
  it('asks before deleting, sends the ids and keeps what failed selected', async () => {
    const { user, callsTo } = renderResources();
    await loaded();
    await user.click(box('Runbook ransomware'));
    await user.click(box('Manuale firewall'));
    await user.click(bar().getByRole('button', { name: 'Move to trash' }));
    const dialog = await screen.findByRole('dialog', { name: 'Move 2 documents to trash?' });
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(callsTo('POST', /^\/documents\/bulk$/)).toHaveLength(1));
    expect(callsTo('POST', /^\/documents\/bulk$/)[0]!.body).toEqual({
      ids: [D_RUNBOOK, D_MANUAL],
      action: 'delete',
    });
    expect(await screen.findByText(/^2 done/)).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole('link', { name: 'Runbook ransomware' })).not.toBeInTheDocument(),
    );
  });

  it('sends the tags and says what was refused and why', async () => {
    const { user, state, callsTo } = renderResources();
    await loaded();
    await user.click(box('Manuale firewall'));
    await user.click(box('Guida EDR'));
    // Made personal by its author meanwhile: no longer the caller's to see or change.
    state.documents.find((d) => d.id === D_MANUAL)!.visibility = 'personal';
    await user.click(bar().getByRole('button', { name: 'Tags…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the tags of 2 documents' });
    await user.type(within(dialog).getByLabelText('Tags to add'), 'nuovo{Enter}');
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }));
    await screen.findByText(/done/);
    expect(callsTo('POST', /bulk/)[0]!.body).toEqual({
      ids: [D_MANUAL, D_EDR],
      action: 'tag',
      add: ['nuovo'],
      remove: [],
    });
    await user.click(screen.getByRole('button', { name: 'Show what failed' }));
    expect(screen.getByText('Manuale firewall', { selector: 'strong' })).toBeInTheDocument();
  });

  it('leaves the failed items selected and lists them', async () => {
    const { user, state } = renderResources();
    await loaded();
    await user.click(box('Runbook ransomware'));
    await user.click(box('Guida EDR'));
    // Gone meanwhile.
    state.documents.find((d) => d.id === D_EDR)!.deleted_at = '2026-04-01T10:00:00Z';
    await user.click(bar().getByRole('button', { name: 'TLP…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the TLP of 2 documents' });
    await chooseOption(user, within(dialog).getByLabelText('TLP classification'), 'green');
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }));

    expect(await screen.findByText('1 done, 1 not found')).toBeInTheDocument();
    expect(bar().getByText('1 selected')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show what failed' }));
    expect(screen.getByText('Guida EDR').closest('li')).not.toBeNull();
    expect(box('Runbook ransomware')).not.toBeChecked();
  });

  it('moves to a collection and changes the visibility', async () => {
    const { user, callsTo } = renderResources();
    await loaded();
    await user.click(box('Runbook ransomware'));
    await user.click(bar().getByRole('button', { name: 'Move…' }));
    let dialog = await screen.findByRole('dialog', { name: 'Move 1 documents' });
    await chooseOption(user, within(dialog).getByLabelText('Collection'), C1);
    await user.click(within(dialog).getByRole('button', { name: 'Move' }));
    await screen.findByText(/^1 done/);
    expect(callsTo('POST', /bulk/)[0]!.body).toEqual({
      ids: [D_RUNBOOK],
      action: 'move',
      collection_id: C1,
      folder_id: null,
    });

    await user.click(box('Runbook ransomware'));
    await user.click(bar().getByRole('button', { name: 'Visibility…' }));
    dialog = await screen.findByRole('dialog', {
      name: 'Change the visibility of 1 documents',
    });
    await chooseOption(user, within(dialog).getByLabelText('Visibility'), 'personal');
    await user.click(within(dialog).getByRole('button', { name: 'Apply' }));
    await waitFor(() =>
      expect(callsTo('POST', /bulk/)[1]?.body).toEqual({
        ids: [D_RUNBOOK],
        action: 'set_visibility',
        visibility: 'personal',
      }),
    );
  });

  it('mirrors the bar in the context menu of a selected row only', async () => {
    const { user } = renderResources();
    await loaded();
    await user.click(box('Runbook ransomware'));
    await user.pointer({ keys: '[MouseRight]', target: rowOf('Runbook ransomware') });
    let menu = within(await screen.findByRole('menu'));
    expect(menu.getByRole('menuitem', { name: 'Tags…' })).toBeInTheDocument();
    expect(menu.queryByRole('menuitem', { name: /^Open/ })).not.toBeInTheDocument();
    await user.keyboard('{Escape}');
    await user.pointer({ keys: '[MouseRight]', target: rowOf('Guida EDR') });
    menu = within(await screen.findByRole('menu'));
    expect(menu.getByRole('menuitem', { name: /^Open/ })).toBeInTheDocument();
    expect(menu.queryByRole('menuitem', { name: 'Tags…' })).not.toBeInTheDocument();
  });

  it('offers no action without the permission', async () => {
    const { user } = renderResources('/resources', READER_ONLY);
    await loaded();
    await user.click(box('Runbook ransomware'));
    expect(bar().getAllByRole('button')).toHaveLength(1);
    expect(bar().getByRole('button', { name: 'Clear selection' })).toBeInTheDocument();
  });

  it('restores several documents from the trash', async () => {
    const { user, callsTo } = renderResources('/resources/trash');
    await screen.findByText('Vecchia bozza');
    await user.click(header());
    await user.click(bar().getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(callsTo('POST', /bulk/)).toHaveLength(1));
    expect(callsTo('POST', /bulk/)[0]!.body).toMatchObject({ action: 'restore' });
    expect(await screen.findByText('2 done')).toBeInTheDocument();
  });

  it('sends more than 200 documents in chunks and merges the results', async () => {
    const many = Array.from({ length: 250 }, (_, i) =>
      makeDocument({ id: `d-many-${i}`, title: `Bulk ${i}` }),
    );
    let requests = 0;
    const { user, callsTo } = renderResources('/resources', undefined, ({ state }) => {
      state.documents = many;
      // The whole lot on one page, and the second request refused as a whole.
      server.use(
        http.get('/api/v1/documents', () =>
          HttpResponse.json({ items: many, total: many.length, limit: 250, offset: 0 }),
        ),
        http.post('/api/v1/documents/bulk', () => {
          requests += 1;
          return requests === 2
            ? HttpResponse.json(errorBody('permission_denied', 'no'), { status: 403 })
            : undefined;
        }),
      );
    });
    await screen.findByText('Bulk 249', undefined, { timeout: 20000 });
    await user.click(screen.getByLabelText('Select all documents on this page'));
    const region = within(screen.getByLabelText('Selected documents'));
    expect(region.getByText('250 selected')).toBeInTheDocument();
    await user.click(region.getByText('TLP…'));
    const dialog = await screen.findByRole('dialog');
    await chooseOption(user, within(dialog).getByLabelText('TLP classification'), 'green');
    await user.click(within(dialog).getByText('Apply'));

    expect(
      await screen.findByText('200 done, 50 refused', undefined, { timeout: 20000 }),
    ).toBeInTheDocument();
    // The mock records the request it answered itself; the refused one never reached it.
    expect(requests).toBe(2);
    expect((callsTo('POST', /bulk/)[0]!.body as { ids: string[] }).ids).toHaveLength(200);
    expect(region.getByText('50 selected')).toBeInTheDocument();
  }, 60000);
});
