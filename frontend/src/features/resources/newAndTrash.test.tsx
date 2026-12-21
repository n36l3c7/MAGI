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
    const { user, state, router } = renderResources('/risorse/nuovo');
    await user.type(await screen.findByLabelText('Titolo'), 'Nuova procedura');
    await chooseOption(user, screen.getByLabelText('Collezione'), 'Incident response');
    expect(screen.getByLabelText('Visibilità')).toHaveValue('personal');
    await user.type(screen.getByLabelText('Testo in Markdown'), '# Procedura');
    await user.type(screen.getByLabelText('Tag'), 'nuovo{Enter}');
    await user.click(screen.getByRole('button', { name: 'Crea il documento' }));

    await waitFor(() =>
      expect(router.state.location.pathname).toMatch(/^\/risorse\/documenti\/d-new-/),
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
    const { user, router } = renderResources('/risorse/nuovo');
    await user.click(await screen.findByRole('button', { name: 'Crea il documento' }));
    expect(screen.getByText('Scrivi il titolo.')).toBeInTheDocument();
    expect(screen.getByText('Scegli una collezione.')).toBeInTheDocument();

    await user.type(screen.getByLabelText('Testo in Markdown'), 'bozza');
    await user.click(screen.getByRole('link', { name: '← Tutti i documenti' }));
    const dialog = await screen.findByRole('dialog', { name: 'Modifiche non salvate' });
    await user.click(within(dialog).getByRole('button', { name: 'Resta qui' }));
    expect(router.state.location.pathname).toBe('/risorse/nuovo');
  });

  it('does not offer sharing without documents.share_own', async () => {
    const { user } = renderResources('/risorse/nuovo', [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    const options = await openSelect(user, await screen.findByLabelText('Visibilità'));
    expect(options.find((o) => o.textContent === 'Condiviso')).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    expect(screen.getByText(/il documento resta personale/)).toBeInTheDocument();
  });

  it('is not available without documents.write_own', async () => {
    renderResources('/risorse/nuovo', READER_ONLY);
    expect(
      await screen.findByRole('heading', { name: 'Non puoi creare documenti' }),
    ).toBeInTheDocument();
  });

  it('preselects the collection passed in the link', async () => {
    renderResources(`/risorse/nuovo?c=${C1}`);
    await waitFor(() => expect(screen.getByLabelText('Collezione')).toHaveValue(C1));
  });
});

describe('trash', () => {
  it('lists own deleted documents and restores one', async () => {
    const { user, state } = renderResources('/risorse/cestino', [
      'sessions.use',
      'documents.read_shared',
      'documents.write_own',
    ]);
    const table = await screen.findByRole('table', { name: 'Documenti eliminati' });
    expect(within(table).getByText('Vecchia bozza')).toBeInTheDocument();
    // Another member's deleted shared document is not for this role.
    expect(within(table).queryByText('Procedura dismessa')).not.toBeInTheDocument();
    await user.click(within(table).getByRole('button', { name: 'Ripristina "Vecchia bozza"' }));
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_TRASHED)!.deleted_at).toBeNull(),
    );
    expect(await screen.findByRole('heading', { name: 'Il cestino è vuoto' })).toBeInTheDocument();
  });

  it('shows deleted shared documents to holders of documents.edit_shared and restores them', async () => {
    const { user, state } = renderResources('/risorse/cestino', EDITOR_PERMISSIONS);
    const table = await screen.findByRole('table', { name: 'Documenti eliminati' });
    expect(within(table).getByText('Procedura dismessa')).toBeInTheDocument();
    await user.click(
      within(table).getByRole('button', { name: 'Ripristina "Procedura dismessa"' }),
    );
    await waitFor(() =>
      expect(state.documents.find((d) => d.id === D_OTHER_TRASHED)!.deleted_at).toBeNull(),
    );
  });

  it('shows an empty trash', async () => {
    renderResources('/risorse/cestino', EDITOR_PERMISSIONS, ({ state }) => {
      state.documents = state.documents.filter((d) => d.deleted_at === null);
    });
    expect(await screen.findByRole('heading', { name: 'Il cestino è vuoto' })).toBeInTheDocument();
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
