import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import { it as strings } from '../../i18n';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, page } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { actionLabel } from './actionLabels';
import { detailLines } from './auditDetails';

const row = (id: string) => ({
  id,
  archived_at: '2026-12-02T10:00:00Z',
  members: 1,
  messages: 24,
});

function open(permissions: string[], failure = false) {
  let rows = [row('s-old')];
  const deleted: string[] = [];
  mockAuthServer(makeMe({ permissions }));
  server.use(
    http.get('/api/v1/users', () => HttpResponse.json(page([]))),
    http.get('/api/v1/roles', () => HttpResponse.json(page([]))),
    http.get('/api/v1/sessions/ownerless', () => HttpResponse.json(page(rows))),
    http.delete('/api/v1/sessions/:id', ({ params }) => {
      if (failure) {
        return HttpResponse.json(errorBody('session_not_found'), { status: 404 });
      }
      deleted.push(String(params['id']));
      rows = [];
      return new HttpResponse(null, { status: 204 });
    }),
  );
  return { ...renderApp('/team'), deleted };
}

const WITH_DELETE = [...ALL_PERMISSIONS, 'users.delete'];
const TAB = 'Sessioni senza proprietario';

describe('ownerless sessions', () => {
  it('has no tab without users.delete', async () => {
    open(ALL_PERMISSIONS);
    await screen.findByRole('tab', { name: 'Membri' });
    expect(screen.queryByRole('tab', { name: TAB })).toBeNull();
  });

  it('lists them and deletes one from the context menu', async () => {
    const { user, deleted } = open(WITH_DELETE);
    await user.click(await screen.findByRole('tab', { name: TAB }));
    const cell = await screen.findByText('s-old');
    await user.pointer({ keys: '[MouseRight]', target: cell.closest('tr')! });
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Eliminare la sessione?' }));
    await user.click(dialog.getByRole('button', { name: 'Elimina' }));
    await waitFor(() => expect(deleted).toEqual(['s-old']));
    expect(await screen.findByText('Nessuna sessione senza proprietario.')).toBeInTheDocument();
  });

  it('keeps the dialog of the button open on a refusal', async () => {
    const { user } = open(WITH_DELETE, true);
    await user.click(await screen.findByRole('tab', { name: TAB }));
    await user.click(await screen.findByRole('button', { name: 'Elimina la sessione s-old' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Eliminare la sessione?' }));
    await user.click(dialog.getByRole('button', { name: 'Elimina' }));
    expect(await dialog.findByRole('alert')).toBeInTheDocument();
  });
});

describe('labels of the new values', () => {
  it.each([
    'provider.model_added',
    'provider.model_updated',
    'provider.model_removed',
    'session.exported',
    'evaluation.run_deleted',
    'attachment.uploaded',
    'attachment.deleted',
    'attachment.saved_as_document',
    'attachment.removed',
    'attachment.tlp_changed',
    'attachment.unsent_removed',
    'answer.regenerated',
    'question.edited',
    'answer.compared',
    'answer.activated',
  ])('names the audit action %s', (code) => {
    expect(actionLabel(code)).not.toBe(code);
  });

  it.each([
    ['expired', 'tempo di conservazione scaduto'],
    ['access_lost', 'accesso alla sessione chiuso'],
  ])('names the reason %s of removed unsent files', (reason, label) => {
    expect(detailLines({ count: 2, reason }, 'attachment.unsent_removed')).toEqual([
      { key: 'count', value: '2' },
      { key: 'motivo', value: label },
    ]);
  });

  it.each([
    'answer_language',
    'max_attachment_mb',
    'unsent_attachment_hours',
    'max_unsent_attachment_gb',
    'attachment_uploads_per_user',
    'attachment_upload_timeout_seconds',
    'attachment_extraction_concurrency',
    'extraction_memory_mb',
  ] as const)('names the setting %s', (key) => {
    expect(strings.governance.settings.labels[key]).toBeTruthy();
  });
});
