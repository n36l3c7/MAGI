import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { applyFormat } from './markdownFormat';
import { buildDiff } from './DiffView';
import {
  C1,
  D_OTHER_TRASHED,
  D_TRASHED,
  EDITOR_PERMISSIONS,
  READER_ONLY,
} from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption, openSelect } from '../../test/select';

describe('new document', () => {
  it('creates a personal document by default and opens it', async () => {
    const { user, state, router } = renderResources('/resources/new');
    await user.type(await screen.findByLabelText('Title'), 'Nuova procedura');
    await chooseOption(user, screen.getByLabelText('Collection'), 'Incident response');
    expect(screen.getByLabelText('Visibility')).toHaveValue('personal');
    await user.type(screen.getByLabelText('Markdown text'), '# Procedura');
    await user.type(screen.getByLabelText('Tags'), 'nuovo{Enter}');
    await user.click(screen.getByRole('button', { name: 'Create document' }));

    await waitFor(() =>
      expect(router.state.location.pathname).toMatch(/^\/resources\/documents\/d-new-/),
    );
    const post = state.calls.find((c) => c.method === 'POST' && c.path === '/documents')!;
    expect(post.body).toMatchObject({
      title: 'Nuova procedura',
      collection_id: C1,
      content: '# Procedura',
      visibility: 'personal',
      tags: ['nuovo'],
    });
  });

  it('asks for a title and a collection, and guards unsaved input', async () => {
    const { user, router } = renderResources('/resources/new');
    await user.click(await screen.findByRole('button', { name: 'Create document' }));
    expect(screen.getByText('Enter the title.')).toBeInTheDocument();
    expect(screen.getByText('Choose a collection.')).toBeInTheDocument();

    await user.type(screen.getByLabelText('Markdown text'), 'bozza');
    await user.click(screen.getByRole('link', { name: '← All documents' }));
    const dialog = await screen.findByRole('dialog', { name: 'Unsaved changes' });
    await user.click(within(dialog).getByRole('button', { name: 'Stay here' }));
    expect(router.state.location.pathname).toBe('/resources/new');
  });

  it('does not offer sharing without documents.share_own', async () => {
    const { user } = renderResources('/resources/new', [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    const options = await openSelect(user, await screen.findByLabelText('Visibility'));
    expect(options.find((o) => o.textContent === 'Shared')).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    expect(screen.getByText(/the document stays personal/)).toBeInTheDocument();
  });

  it('is not available without documents.write_own', async () => {
    renderResources('/resources/new', READER_ONLY);
    expect(
      await screen.findByRole('heading', { name: 'You cannot create documents' }),
    ).toBeInTheDocument();
  });

  it('preselects the collection passed in the link', async () => {
    renderResources(`/resources/new?c=${C1}`);
    await waitFor(() => expect(screen.getByLabelText('Collection')).toHaveValue(C1));
  });
});

describe('trash', () => {
  it('lists own deleted documents and restores one', async () => {
    const { user, state } = renderResources('/resources/trash', [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    const table = await screen.findByRole('table', { name: 'Deleted documents' });
    expect(within(table).getByText('Vecchia bozza')).toBeInTheDocument();
    // Another member's deleted shared document is not for this role.
    expect(within(table).queryByText('Procedura dismessa')).not.toBeInTheDocument();
    await user.click(within(table).getByRole('button', { name: 'Restore "Vecchia bozza"' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_TRASHED)!.deleted_at).toBeNull(),
    );
    expect(await screen.findByRole('heading', { name: 'The trash is empty' })).toBeInTheDocument();
  });

  it('shows deleted shared documents to holders of documents.edit_shared and restores them', async () => {
    const { user, state } = renderResources('/resources/trash', EDITOR_PERMISSIONS);
    const table = await screen.findByRole('table', { name: 'Deleted documents' });
    expect(within(table).getByText('Procedura dismessa')).toBeInTheDocument();
    await user.click(within(table).getByRole('button', { name: 'Restore "Procedura dismessa"' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_OTHER_TRASHED)!.deleted_at).toBeNull(),
    );
  });

  it('shows an empty trash', async () => {
    renderResources('/resources/trash', EDITOR_PERMISSIONS, ({ state }) => {
      state.documents = state.documents.filter((d) => d.deleted_at === null);
    });
    expect(await screen.findByRole('heading', { name: 'The trash is empty' })).toBeInTheDocument();
  });
});

describe('pure helpers', () => {
  const placeholders = {
    bold: 'b',
    italic: 'i',
    heading: '',
    link: 'l',
    code: 'c',
    list: '',
    quote: '',
  };

  it('wraps a selection in Markdown syntax', () => {
    expect(applyFormat('uno due', 4, 7, 'bold', placeholders)).toMatchObject({
      value: 'uno **due**',
    });
    expect(applyFormat('', 0, 0, 'code', placeholders).value).toBe('`c`');
    expect(applyFormat('a\nb', 0, 3, 'list', placeholders).value).toBe('- a\n- b');
  });

  it('builds a line diff with word marks for paired changed lines', () => {
    const rows = buildDiff('uno\ndue tre\nquattro\n', 'uno\ndue cinque\nquattro\nsei\n');
    expect(rows.map((r) => r.kind)).toEqual(['same', 'removed', 'added', 'same', 'added']);
    const removed = rows[1]!;
    const added = rows[2]!;
    expect(
      'words' in removed && removed.words?.filter((w) => w.changed).map((w) => w.text),
    ).toEqual(['tre']);
    expect('words' in added && added.words?.filter((w) => w.changed).map((w) => w.text)).toEqual([
      'cinque',
    ]);
  });
});
