import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { EvalRun } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const READER = ['sessions.use', 'documents.read_shared', 'evaluation.read'];

const run = {
  id: 'r1',
  label: 'Base',
  status: 'done',
  mode: 'retrieval',
  started_at: '2026-12-22T10:00:00Z',
  finished_at: '2026-12-22T10:05:00Z',
  metrics: null,
} as unknown as EvalRun;

function open(permissions: string[], refused = false) {
  let runs = [run];
  const deleted: string[] = [];
  mockAuthServer(makeMe({ permissions }));
  server.use(
    http.get('/api/v1/evaluation/runs', () =>
      HttpResponse.json({ items: runs, total: runs.length, limit: 50, offset: 0 }),
    ),
    http.delete('/api/v1/evaluation/runs/:id', ({ params }) => {
      if (refused) {
        return HttpResponse.json(errorBody('run_in_progress'), { status: 409 });
      }
      deleted.push(String(params['id']));
      runs = [];
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return { ...renderApp('/stato/valutazione/esecuzioni'), deleted };
}

describe('deleting an evaluation run', () => {
  const MANAGER = [...READER, 'evaluation.manage'];

  it('is not offered without evaluation.manage', async () => {
    const { user } = open(READER);
    const link = await screen.findByRole('link', { name: 'Base' });
    expect(screen.queryByRole('button', { name: 'Elimina Base' })).toBeNull();
    await user.pointer({ keys: '[MouseRight]', target: link.closest('tr')! });
    expect(screen.queryByRole('menuitem', { name: 'Elimina' })).toBeNull();
  });

  it('deletes from the button after a confirmation', async () => {
    const { user, deleted } = open(MANAGER);
    await user.click(await screen.findByRole('button', { name: 'Elimina Base' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Eliminare l’esecuzione?' }));
    await user.click(dialog.getByRole('button', { name: 'Elimina' }));
    await waitFor(() => expect(deleted).toEqual(['r1']));
    await waitFor(() => expect(screen.queryByRole('link', { name: 'Base' })).toBeNull());
  });

  it('says from the context menu that a running one stays', async () => {
    const { user } = open(MANAGER, true);
    const link = await screen.findByRole('link', { name: 'Base' });
    await user.pointer({ keys: '[MouseRight]', target: link.closest('tr')! });
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Eliminare l’esecuzione?' }));
    await user.click(dialog.getByRole('button', { name: 'Elimina' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent('L’esecuzione è in corso');
  });
});
