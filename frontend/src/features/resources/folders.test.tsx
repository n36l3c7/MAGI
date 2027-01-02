import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import type { UserEvent } from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { ApiError } from '../../api/errors';
import { C1, D_RUNBOOK, READER_ONLY, makeFolder } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption } from '../../test/select';
import { resourceErrorMessage } from './messages';

const F_IR = 'f1111111-1111-4111-8111-111111111111';
const F_LOG = 'f2222222-2222-4222-8222-222222222222';
const F_NET = 'f3333333-3333-4333-8333-333333333333';

type Setup = NonNullable<Parameters<typeof renderResources>[2]>;

const withFolders: Setup = ({ state }) => {
  state.folders = [
    makeFolder({ id: F_IR, name: 'Procedure' }),
    makeFolder({ id: F_NET, name: 'Rete' }),
    makeFolder({ id: F_LOG, name: 'Log', parent_id: F_IR, depth: 2 }),
  ];
};

const open = async (route = `/resources?c=${C1}`, permissions?: string[], empty = false) => {
  const app = renderResources(route, permissions, withFolders);
  const tree = await screen.findByRole('tree', { name: 'Folders' });
  await within(tree).findByRole('treeitem', { name: /Procedure/ });
  // An empty folder shows no table.
  if (!empty) await screen.findByRole('table', { name: 'Documents' });
  return { ...app, tree };
};

const item = (tree: HTMLElement, name: RegExp) => within(tree).getByRole('treeitem', { name });
const table = () => screen.getByRole('table', { name: 'Documents' });
const folderRow = (name: string) =>
  within(table()).getByRole('link', { name }).closest('tr') as HTMLTableRowElement;
const menuNames = () =>
  within(screen.getByRole('menu'))
    .getAllByRole('menuitem')
    .map((i) => i.firstElementChild?.textContent);
const rightClick = (user: UserEvent, target: Element) =>
  user.pointer({ keys: '[MouseRight]', target });

const FOLDER_MENU = [
  'Open',
  'New folder',
  'New document',
  'Import a file',
  'Rename',
  'Move to…',
  'Delete folder',
];

function transfer() {
  const data = new Map<string, string>();
  return {
    get types() {
      return [...data.keys()];
    },
    setData: (type: string, value: string) => data.set(type, value),
    getData: (type: string) => data.get(type) ?? '',
  };
}

describe('folders: explorer', () => {
  it('lists folders before documents and opens them, with breadcrumbs and Back', async () => {
    const { user, router, callsTo } = await open();
    const rows = within(table()).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Procedure');
    expect(rows[1]).toHaveTextContent('Rete');
    expect(rows[2]).toHaveTextContent('Runbook ransomware');
    expect(callsTo('GET', /^\/documents$/).at(-1)?.query.folder_id).toBe('root');

    await user.dblClick(folderRow('Procedure').cells[1]!);
    await waitFor(() => expect(router.state.location.search).toBe(`?c=${C1}&f=${F_IR}`));
    const crumbs = screen.getByRole('navigation', { name: 'Path' });
    expect(within(crumbs).getByRole('link', { name: 'Procedure' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    await within(table()).findByRole('link', { name: 'Log' });

    folderRow('Log').focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(router.state.location.search).toBe(`?c=${C1}&f=${F_LOG}`));
    expect(await screen.findByText('The folder is empty')).toBeInTheDocument();

    await router.navigate(-1);
    await waitFor(() => expect(router.state.location.search).toBe(`?c=${C1}&f=${F_IR}`));
  });

  it('walks the tree with the arrows, opening and closing', async () => {
    const { user, tree, router } = await open();
    const top = item(tree, /Incident response/);
    top.focus();
    await user.keyboard('{ArrowDown}');
    expect(item(tree, /Procedure/)).toHaveFocus();
    await user.keyboard('{ArrowLeft}');
    expect(item(tree, /Procedure/)).toHaveAttribute('aria-expanded', 'false');
    expect(within(tree).queryByRole('treeitem', { name: /^Log/ })).not.toBeInTheDocument();
    await user.keyboard('{ArrowRight}');
    await user.keyboard('{ArrowRight}');
    expect(item(tree, /^Log/)).toHaveFocus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(router.state.location.search).toBe(`?c=${C1}&f=${F_LOG}`));
  });

  it('creates a folder inside the open one and shows a refusal', async () => {
    const { user, state, callsTo } = await open(`/resources?c=${C1}&f=${F_IR}`);
    await user.click(screen.getByRole('button', { name: 'New folder' }));
    const dialog = within(await screen.findByRole('dialog'));
    await user.type(dialog.getByLabelText('Name'), 'Playbook');
    state.folderError = { status: 409, code: 'folder_name_taken' };
    await user.click(dialog.getByRole('button', { name: 'Create' }));
    expect(await dialog.findByText('A folder with this name already exists here.')).toBeVisible();
    state.folderError = null;
    await user.click(dialog.getByRole('button', { name: 'Create' }));
    await within(table()).findByRole('link', { name: 'Playbook' });
    expect(callsTo('POST', /folders$/).at(-1)?.body).toEqual({
      name: 'Playbook',
      parent_id: F_IR,
    });
  });

  it('renames with F2, inline', async () => {
    const { user, callsTo } = await open();
    folderRow('Rete').focus();
    await user.keyboard('{F2}');
    const input = screen.getByRole('textbox', { name: 'New name of "Rete"' });
    expect(input).toHaveFocus();
    await user.clear(input);
    await user.type(input, 'Reti{Enter}');
    await within(table()).findByRole('link', { name: 'Reti' });
    expect(callsTo('PATCH', /folders/)[0]?.body).toEqual({ name: 'Reti' });
  });

  it('deletes after saying where the content goes, and leaves the deleted folder', async () => {
    const { user, router, callsTo } = await open(`/resources?c=${C1}&f=${F_LOG}`, undefined, true);
    const tree = screen.getByRole('tree');
    item(tree, /Procedure/).focus();
    await user.keyboard('{Delete}');
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getByText(/move to the parent folder/)).toBeInTheDocument();
    await user.click(dialog.getByRole('button', { name: 'Delete folder' }));
    await waitFor(() => expect(callsTo('DELETE', /folders/)).toHaveLength(1));
    await waitFor(() => expect(router.state.location.search).toBe(`?c=${C1}`));
  });

  it('moves a document with the dialog and a folder by drag and drop', async () => {
    const { user, callsTo, tree, state } = await open();
    const doc = within(table()).getByText('Runbook ransomware').closest('tr')!;
    await rightClick(user, doc);
    await user.click(screen.getByRole('menuitem', { name: 'Move to…' }));
    const dialog = within(await screen.findByRole('dialog'));
    await chooseOption(user, dialog.getByRole('combobox'), F_LOG);
    await user.click(dialog.getByRole('button', { name: 'Move' }));
    await waitFor(() =>
      expect(callsTo('PATCH', /documents/)[0]?.body).toEqual({ folder_id: F_LOG }),
    );
    await waitFor(() =>
      expect(within(table()).queryByText('Runbook ransomware')).not.toBeInTheDocument(),
    );

    const dataTransfer = transfer();
    fireEvent.dragStart(folderRow('Rete'), { dataTransfer });
    const target = item(tree, /Procedure/);
    fireEvent.dragOver(target, { dataTransfer });
    fireEvent.drop(target, { dataTransfer });
    await waitFor(() => expect(callsTo('PATCH', /folders/)[0]?.body).toEqual({ parent_id: F_IR }));
    expect(state.documents.find((d) => d.id === D_RUNBOOK)?.folder_id).toBe(F_LOG);
  });

  it('shows the refusal of a drop', async () => {
    const { tree, state } = await open();
    state.folderError = { status: 422, code: 'folder_too_deep' };
    const dataTransfer = transfer();
    fireEvent.dragStart(folderRow('Rete'), { dataTransfer });
    fireEvent.drop(item(tree, /Procedure/), { dataTransfer });
    expect(await screen.findByText(/eight levels deep/)).toBeInTheDocument();
  });

  it('has a context menu on rows, tree nodes, breadcrumbs and empty space', async () => {
    const { user, tree } = await open();
    await rightClick(user, folderRow('Rete'));
    expect(menuNames()).toEqual(FOLDER_MENU);
    await user.keyboard('{Escape}');

    await rightClick(user, item(tree, /Procedure/));
    // A node with subfolders also opens and closes from the menu.
    expect(menuNames()).toEqual(['Open', 'Collapse', ...FOLDER_MENU.slice(1)]);
    await user.keyboard('{Escape}');

    const crumbs = screen.getByRole('navigation', { name: 'Path' });
    await rightClick(user, within(crumbs).getByRole('link', { name: 'Incident response' }));
    expect(menuNames()).toEqual(['Open', 'New folder', 'New document', 'Import a file']);
    await user.keyboard('{Escape}');

    await rightClick(user, table().parentElement!);
    expect(menuNames()).toEqual(['New folder', 'New document', 'Import a file']);
    expect(screen.getAllByRole('menu')).toHaveLength(1);
  });

  it('offers no folder actions without documents.edit_shared', async () => {
    const { user, tree } = await open(`/resources?c=${C1}`, READER_ONLY);
    expect(screen.queryByRole('button', { name: 'New folder' })).not.toBeInTheDocument();
    await rightClick(user, folderRow('Rete'));
    expect(menuNames()).toEqual(['Open']);
    await user.keyboard('{Escape}');
    item(tree, /Procedure/).focus();
    await user.keyboard('{F2}{Delete}');
    expect(screen.queryByRole('textbox', { name: /New name/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(folderRow('Rete')).not.toHaveAttribute('draggable');
  });

  it('creates a new document in the open folder', async () => {
    const { user, router, callsTo } = await open(`/resources?c=${C1}&f=${F_IR}`);
    await user.click(screen.getAllByRole('link', { name: 'New document' })[0]!);
    await waitFor(() => expect(router.state.location.search).toBe(`?c=${C1}&f=${F_IR}`));
    await user.type(await screen.findByLabelText(/Title/), 'Notes');
    await user.click(screen.getByRole('button', { name: 'Create document' }));
    await waitFor(() =>
      expect(callsTo('POST', /^\/documents$/)[0]?.body).toMatchObject({ folder_id: F_IR }),
    );
  });

  it('explains the limit on the number of folders and a held collection', () => {
    const text = (code: string) => resourceErrorMessage(new ApiError(409, code, ''));
    expect(text('too_many_folders')).toMatch(/maximum number of folders/);
    expect(text('collection_held')).toMatch(/may not be able to see/);
  });
});
