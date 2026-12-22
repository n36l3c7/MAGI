import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { Comment, CommentThread } from '../../api/types';
import { errorBody } from '../../test/fixtures';
import { BRUNO, D_PERSONAL, D_RUNBOOK, EDITOR_PERMISSIONS } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { server } from '../../test/server';
import { findQuote } from './anchor';

const PERMISSIONS = [...EDITOR_PERMISSIONS, 'comments.write'];

function comment(overrides: Partial<Comment> = {}): Comment {
  return {
    id: 'k1',
    document_id: D_RUNBOOK,
    parent_id: null,
    version_number: 1,
    private: false,
    deleted: false,
    author_id: BRUNO,
    author_display_name: 'Bruno',
    author_deleted: false,
    own: false,
    body: 'Da controllare <img src=x onerror=alert(1)>',
    anchor: null,
    mentions: [],
    created_at: '2026-05-01T10:00:00Z',
    edited_at: null,
    resolved_at: null,
    resolved_by_name: null,
    resolved_by_deleted: false,
    can_edit: false,
    can_delete: false,
    can_resolve: true,
    ...overrides,
  };
}

function serve(threads: CommentThread[]) {
  const posted: unknown[] = [];
  server.use(
    http.get('/api/v1/documents/:id/comments', () =>
      HttpResponse.json({
        items: threads,
        total: threads.length,
        limit: 100,
        offset: 0,
        comment_count: threads.length,
        open_threads: threads.length,
      }),
    ),
    http.post('/api/v1/documents/:id/comments', async ({ request }) => {
      posted.push(await request.json());
      return HttpResponse.json(comment(), { status: 201 });
    }),
    http.get('/api/v1/documents/:id/mentionable', () =>
      HttpResponse.json(errorBody('not_found'), { status: 404 }),
    ),
  );
  return posted;
}

const route = (id: string) => `/risorse/documenti/${id}?tab=comments`;

describe('document comments', () => {
  it('lists threads with replies, keeps HTML as text and hides deleted bodies', async () => {
    serve([
      {
        ...comment({ deleted: true, body: '', author_display_name: null, can_resolve: false }),
        replies: [comment({ id: 'k2', parent_id: 'k1', body: 'Fatto', can_resolve: false })],
      },
      { ...comment({ id: 'k3' }), replies: [] },
    ]);
    renderResources(route(D_RUNBOOK), PERMISSIONS);
    expect(await screen.findByText('Fatto')).toBeInTheDocument();
    expect(screen.getByRole('article', { name: 'Commento eliminato' })).toBeInTheDocument();
    expect(screen.getByText(/<img src=x/)).toBeInTheDocument();
    expect(document.querySelector('img')).toBeNull();
    expect(screen.queryByText('Note private: le vedi solo tu')).not.toBeInTheDocument();
  });

  it('says when a quoted passage is gone and offers the actions by right click', async () => {
    serve([
      {
        ...comment({ anchor: { quote: 'frase sparita', prefix: '', suffix: '' } }),
        replies: [],
      },
    ]);
    const { user } = renderResources(route(D_RUNBOOK), PERMISSIONS);
    expect(await screen.findByText(/Passaggio non più presente.*versione 1/)).toBeInTheDocument();
    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('article', { name: 'Commento di Bruno' }),
    });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul commento' });
    expect(within(menu).getByRole('menuitem', { name: 'Rispondi' })).toBeInTheDocument();
    expect(within(menu).getByRole('menuitem', { name: 'Segna come risolta' })).toBeInTheDocument();
    expect(within(menu).queryByRole('menuitem', { name: 'Elimina' })).not.toBeInTheDocument();
  });

  it('treats a typed mention as text when the server has no suggestions', async () => {
    const posted = serve([]);
    const { user } = renderResources(route(D_PERSONAL), PERMISSIONS);
    expect(await screen.findByText('Note private: le vedi solo tu')).toBeInTheDocument();
    const field = screen.getByRole('textbox', { name: 'Nuovo commento' });
    await user.type(field, 'ciao @bru');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Pubblica il commento' }));
    await waitFor(() => expect(posted).toEqual([{ body: 'ciao @bru' }]));
  });

  it('completes a mention from the suggestions', async () => {
    const posted = serve([]);
    server.use(
      http.get('/api/v1/documents/:id/mentionable', () =>
        HttpResponse.json({
          items: [{ user_id: BRUNO, display_name: 'Bruno Neri', deleted: false }],
        }),
      ),
    );
    const { user } = renderResources(route(D_RUNBOOK), PERMISSIONS);
    const field = await screen.findByRole('textbox', { name: 'Nuovo commento' });
    await user.type(field, '@br');
    await screen.findByRole('option', { name: /Bruno Neri/ });
    await user.keyboard('{Enter}');
    expect(field).toHaveValue('@Bruno Neri ');
    await user.click(screen.getByRole('button', { name: 'Pubblica il commento' }));
    await waitFor(() =>
      expect(posted).toEqual([{ body: '@Bruno Neri', mention_user_ids: [BRUNO] }]),
    );
  });

  it('comments the selected passage of the text', async () => {
    const posted = serve([]);
    const { user } = renderResources(`/risorse/documenti/${D_RUNBOOK}`, PERMISSIONS);
    const button = await screen.findByRole('button', { name: 'Commenta la selezione' });
    const text = button.parentElement!.nextElementSibling!;
    const node = document.createTreeWalker(text, NodeFilter.SHOW_TEXT).nextNode()!;
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, 4);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
    fireEvent.contextMenu(text);
    await user.click(await screen.findByRole('menuitem', { name: 'Commenta la selezione' }));
    await user.type(await screen.findByRole('textbox', { name: 'Nuovo commento' }), 'qui');
    await user.click(screen.getByRole('button', { name: 'Pubblica il commento' }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({
      body: 'qui',
      anchor: { quote: node.textContent!.slice(0, 4) },
    });
  });

  it('tags private notes and keeps the mentions when editing', async () => {
    serve([
      {
        ...comment({
          private: true,
          own: true,
          can_edit: true,
          body: 'ciao @Vecchio Nome',
          mentions: [{ user_id: BRUNO, display_name: 'Bruno Neri', deleted: false }],
        }),
        replies: [],
      },
    ]);
    const patched: unknown[] = [];
    server.use(
      http.patch('/api/v1/comments/:id', async ({ request }) => {
        patched.push(await request.json());
        return HttpResponse.json(comment());
      }),
    );
    const { user } = renderResources(route(D_RUNBOOK), PERMISSIONS);
    const article = await screen.findByRole('article', { name: 'Commento di Bruno' });
    expect(within(article).getByText('Nota privata')).toBeInTheDocument();
    await user.click(within(article).getByRole('button', { name: 'Modifica' }));
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(patched).toEqual([{ body: 'ciao @Vecchio Nome', mention_user_ids: [BRUNO] }]),
    );
  });

  it('sends an empty list when the mention is taken out of the text', async () => {
    serve([
      {
        ...comment({
          own: true,
          can_edit: true,
          body: '@Bruno Neri guarda',
          mentions: [{ user_id: BRUNO, display_name: 'Bruno Neri', deleted: false }],
        }),
        replies: [],
      },
    ]);
    const patched: unknown[] = [];
    server.use(
      http.patch('/api/v1/comments/:id', async ({ request }) => {
        patched.push(await request.json());
        return HttpResponse.json(comment());
      }),
    );
    const { user } = renderResources(route(D_RUNBOOK), PERMISSIONS);
    const article = await screen.findByRole('article', { name: 'Commento di Bruno' });
    await user.click(within(article).getByRole('button', { name: 'Modifica' }));
    const field = screen.getByRole('textbox', { name: 'Modifica il commento' });
    await user.clear(field);
    await user.type(field, 'guarda');
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    await waitFor(() => expect(patched).toEqual([{ body: 'guarda', mention_user_ids: [] }]));
  });

  it('finds the occurrence whose surroundings fit', () => {
    expect(findQuote('uno rosso, due rosso', { quote: 'rosso', prefix: 'due ', suffix: '' })).toBe(
      15,
    );
    expect(findQuote('niente', { quote: 'rosso', prefix: '', suffix: '' })).toBe(-1);
  });
});

describe('comments of deleted accounts', () => {
  it('names a deleted author and resolver from the flags', async () => {
    serve([
      {
        ...comment({
          author_display_name: 'Deleted user',
          author_deleted: true,
          resolved_at: '2026-05-02T10:00:00Z',
          resolved_by_name: 'Deleted user',
          resolved_by_deleted: true,
        }),
        replies: [],
      },
    ]);
    renderResources(route(D_RUNBOOK), PERMISSIONS);
    const article = await screen.findByRole('article', { name: 'Commento di Utente eliminato' });
    expect(within(article).getByText('Utente eliminato')).toBeInTheDocument();
    expect(within(article).getByText('Risolta da Utente eliminato')).toBeInTheDocument();
  });
});
