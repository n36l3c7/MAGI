import type { UserEvent } from '@testing-library/user-event';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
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

const open = (id: string, tab?: string) => `/resources/documents/${id}${tab ? `?tab=${tab}` : ''}`;
const editor = () => screen.findByLabelText('Markdown text');
const TRASHED = 'd5555555-5555-4555-8555-555555555555';

const goToList = (user: UserEvent) =>
  user.click(
    within(screen.getByRole('navigation', { name: 'Breadcrumb' })).getByRole('link', {
      name: 'Resources',
    }),
  );

/** Opens the overflow menu of the document page and chooses a row. */
async function chooseFromMenu(user: UserEvent, item: string) {
  await user.click(await screen.findByRole('button', { name: 'More actions' }));
  await user.click(screen.getByRole('menuitem', { name: new RegExp(`^${item}`) }));
}

/** A reader (or a deleted document) is offered export and print, and nothing else. */
async function expectOnlyExportActions(user: UserEvent) {
  await user.click(await screen.findByRole('button', { name: 'More actions' }));
  expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
    'Export to Markdown',
    'Print / PDF',
  ]);
  await user.keyboard('{Escape}');
}

describe('document view', () => {
  it('shows the title, the badges and the rendered content', async () => {
    renderResources(open(D_RUNBOOK));
    expect(
      await screen.findByRole('heading', { name: 'Runbook ransomware', level: 1 }),
    ).toBeInTheDocument();
    const badges = screen.getByRole('list', { name: 'Document properties' });
    expect(within(badges).getByText('Runbook')).toBeInTheDocument();
    expect(within(badges).getByText('TLP:AMBER')).toBeInTheDocument();
    expect(within(badges).getByText('Shared')).toBeInTheDocument();
    // The rail carries the metadata, the AT FIELD list and the indexing state.
    const rail = screen.getByRole('region', { name: 'Metadata' });
    expect(within(rail).getByText('Indexed')).toBeInTheDocument();
    expect(within(rail).getByText('Incident response')).toBeInTheDocument();
    const atField = screen.getByRole('region', { name: 'AT FIELD' });
    expect(within(atField).getAllByText(/^(allowed|excluded)$/).length).toBeGreaterThan(0);
    expect(within(badges).queryByText('Text changed')).not.toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: 'Ransomware', level: 1 }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual([
      'Content',
      'Edit',
      'Metadata',
      'Versions',
      'Entities',
      'Comments',
    ]);
  });

  it('offers the original of an imported document and says the text was modified', async () => {
    renderResources(open(D_MANUAL));
    const link = await screen.findByRole('link', { name: 'Download original file' });
    expect(link).toHaveAttribute('href', `/api/v1/documents/${D_MANUAL}/original`);
    expect(screen.getByText('Text changed')).toBeInTheDocument();
    expect(screen.getByText(/after the import/)).toBeInTheDocument();
  });

  it('shows the import note of a document without extractable text', async () => {
    renderResources(open(D_MANUAL), undefined, ({ state }) => {
      const doc = state.documents.find((d) => d.id === D_MANUAL)!;
      doc.import_note = 'No extractable text was found';
      doc.content = '';
    });
    expect(await screen.findByText(/no extractable text was found/)).toBeInTheDocument();
    expect(screen.getByText('The document is empty.')).toBeInTheDocument();
  });

  it('shows a neutral not-found message for a missing document and for a hidden one', async () => {
    const first = renderResources(open('00000000-0000-4000-8000-000000000000'));
    expect(await screen.findByRole('heading', { name: 'Document not found' })).toBeInTheDocument();
    expect(
      screen.getByText('The document does not exist or is not available to you.'),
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
    expect(await screen.findByRole('heading', { name: 'Document not found' })).toBeInTheDocument();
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
    const preview = screen.getByRole('region', { name: 'Preview' });
    expect(within(preview).getByText(/Nuova riga\./)).toBeInTheDocument();
    await user.type(screen.getByLabelText(/Version note/), 'Aggiunta riga');
    await user.click(screen.getByRole('button', { name: 'Save a new version' }));

    expect(await screen.findByText(/Saved as version 3/)).toHaveTextContent('reindexed');
    const put = callsTo('PUT', /\/content$/)[0]!;
    expect(put.body).toMatchObject({ note: 'Aggiunta riga' });
    expect((put.body as { content: string }).content).toContain('Nuova riga.');
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.index_status).toBe('pending');
    expect(screen.getByRole('button', { name: 'Save a new version' })).toBeDisabled();
  });

  it('says no new version was created when the content is identical', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'edit'));
    server.use(
      http.put(`/api/v1/documents/${D_RUNBOOK}/content`, () =>
        HttpResponse.json({ created: false, version_number: 1, document: {} }),
      ),
    );
    await user.type(await editor(), ' ');
    await user.click(screen.getByRole('button', { name: 'Save a new version' }));
    expect(
      await screen.findByText('No new version: the content is identical to version 1.'),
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
    await user.click(screen.getByRole('button', { name: 'Save a new version' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('The data entered is not valid');
    expect(((await editor()) as HTMLTextAreaElement).value).toContain('extra');

    server.use(
      http.put(`/api/v1/documents/${D_RUNBOOK}/content`, () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Save a new version' }));
    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent(
        'You do not have permission for this action.',
      ),
    );
  });

  it('applies toolbar syntax to the text', async () => {
    const { user } = renderResources(open(D_RUNBOOK, 'edit'));
    const area = (await editor()) as HTMLTextAreaElement;
    const toolbar = screen.getByRole('toolbar', { name: 'Markdown formatting' });
    await user.click(within(toolbar).getByRole('button', { name: 'Bold' }));
    expect(area.value).toContain('**text**');
    await user.click(within(toolbar).getByRole('button', { name: 'Bullet list' }));
    expect(area.value).toMatch(/^- /m);
  });

  it('asks before leaving with unsaved changes, and lets the user stay or leave', async () => {
    const { user, router } = renderResources(open(D_RUNBOOK, 'edit'));
    await user.type(await editor(), ' modifica');
    expect(screen.getByRole('tab', { name: 'Edit (not saved)' })).toBeInTheDocument();
    await goToList(user);
    const dialog = await screen.findByRole('dialog', { name: 'Unsaved changes' });
    await user.click(within(dialog).getByRole('button', { name: 'Stay here' }));
    expect(router.state.location.pathname).toBe(`/resources/documents/${D_RUNBOOK}`);
    expect(((await editor()) as HTMLTextAreaElement).value).toContain('modifica');

    await goToList(user);
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', {
        name: 'Leave without saving',
      }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
  });

  it('keeps the draft when switching tab and does not ask once it is discarded', async () => {
    const { user, router } = renderResources(open(D_RUNBOOK, 'edit'));
    await user.type(await editor(), ' bozza');
    await user.click(screen.getByRole('tab', { name: /Versions/ }));
    await user.click(screen.getByRole('tab', { name: /Edit/ }));
    expect(((await editor()) as HTMLTextAreaElement).value).toContain('bozza');
    await user.click(screen.getByRole('button', { name: 'Discard changes' }));
    await goToList(user);
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('warns that editing an imported document keeps the original intact', async () => {
    renderResources(open(D_MANUAL, 'edit'));
    expect(await screen.findByText(/the original file stays untouched/i)).toBeInTheDocument();
  });
});

describe('actions and permissions', () => {
  it('re-indexes a document', async () => {
    const { user, callsTo } = renderResources(open(D_RUNBOOK));
    await chooseFromMenu(user, 'Reindex');
    await waitFor(() => expect(callsTo('POST', /reindex$/)).toHaveLength(1));
    expect(await screen.findByText('Reindexing requested.')).toBeInTheDocument();
  });

  it('deletes a document after confirmation and lands in the trash', async () => {
    const { user, state, router } = renderResources(open(D_RUNBOOK));
    await chooseFromMenu(user, 'Delete');
    const dialog = await screen.findByRole('dialog', { name: 'Delete the document?' });
    expect(dialog).toHaveTextContent('stays readable from the sessions that cited it');
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/resources/trash'));
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.deleted_at).not.toBeNull();
    const trash = await screen.findByRole('table', { name: 'Deleted documents' });
    expect(await within(trash).findByText('Runbook ransomware')).toBeInTheDocument();
  });

  it('shows a deleted document as such and restores it', async () => {
    const { user, state } = renderResources(open(TRASHED));
    const badges = await screen.findByRole('list', { name: 'Document properties' });
    expect(within(badges).getByText('Deleted')).toBeInTheDocument();
    await expectOnlyExportActions(user);
    await user.click(screen.getByRole('button', { name: 'Restore' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === TRASHED)!.deleted_at).toBeNull(),
    );
  });

  it('a reader sees no edit actions and read-only tabs', async () => {
    const { user } = renderResources(open(D_EDR), READER_ONLY);
    await screen.findByRole('heading', { name: 'Guida EDR', level: 1 });
    await expectOnlyExportActions(user);
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Edit' }));
    expect(await screen.findByText(/does not allow you to change the content/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Markdown text')).not.toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Metadata' }));
    expect(await screen.findByText(/only allows you to read the metadata/)).toBeInTheDocument();
    expect(screen.getByLabelText('Title')).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Save metadata' })).not.toBeInTheDocument();
  });

  it('writing only your own documents does not allow editing a shared one of someone else; an editor can', async () => {
    const { unmount, user: writer } = renderResources(open(D_EDR), [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    await screen.findByRole('heading', { name: 'Guida EDR', level: 1 });
    await expectOnlyExportActions(writer);
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument();
    unmount();
    const { user } = renderResources(open(D_EDR), EDITOR_PERMISSIONS);
    await user.click(await screen.findByRole('button', { name: 'More actions' }));
    expect(screen.getByRole('menuitem', { name: /^Delete/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: 'Reindex' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument();
  });

  it('shows a 403 from the server on a delete inside the dialog', async () => {
    const { user } = renderResources(open(D_RUNBOOK));
    server.use(
      http.delete(`/api/v1/documents/${D_RUNBOOK}`, () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    await chooseFromMenu(user, 'Delete');
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'You do not have permission',
    );
  });
});

describe('document title menu', () => {
  it('offers the actions of the page on right click', async () => {
    renderResources(open(D_RUNBOOK));
    fireEvent.contextMenu(
      await screen.findByRole('heading', { name: 'Runbook ransomware', level: 1 }),
    );
    const menu = await screen.findByRole('menu', { name: 'Document actions' });
    const rows = within(menu).getAllByRole('menuitem');
    expect(rows.map((i) => i.textContent)).toEqual(
      expect.arrayContaining(['Edit', 'Export to Markdown', 'Print / PDF']),
    );
  });
});
