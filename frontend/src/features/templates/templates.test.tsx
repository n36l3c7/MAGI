import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { SessionTemplate } from '../../api/types';
import { makeProvider } from '../../test/fixtures';
import { makeCollection, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';

const template: SessionTemplate = {
  id: 't1',
  owner_id: 'u1',
  owner_display_name: 'Alice Rossi',
  owner_deleted: false,
  owned: true,
  can_edit: true,
  name: 'Triage',
  visibility: 'personal',
  description: 'Primo esame',
  instructions: 'Rispondi per punti',
  collection_ids: ['c1'],
  pinned_documents: [],
  collections_unavailable: 0,
  pins_unavailable: 0,
  model_knowledge: null,
  suggestions_enabled: null,
  provider_id: null,
  model: null,
  first_message: 'Che cosa è successo?',
  created_at: '2026-05-01T10:00:00Z',
  updated_at: '2026-05-01T10:00:00Z',
};

const backend = () => ({
  providers: [makeProvider({ id: 'claude', display_name: 'Claude' })],
  models: { claude: [{ id: 'claude-test', display_name: 'Claude Test', context_window: null }] },
  collections: [makeCollection({ id: 'c1', name: 'Procedure', allowed_providers: ['claude'] })],
  sessions: [makeSession()],
});

function serveTemplates() {
  server.use(
    http.get('/api/v1/session-templates', () =>
      HttpResponse.json({ items: [template], total: 1, limit: 50, offset: 0 }),
    ),
  );
}

describe('session templates', () => {
  it('lists templates with the same actions on buttons and context menu', async () => {
    serveTemplates();
    const { user } = renderSessions('/sessions/templates', { backend: backend() });
    const heading = await screen.findByRole('heading', { name: 'Triage' });
    await user.pointer({ keys: '[MouseRight]', target: heading });
    const menu = await screen.findByRole('menu', { name: 'Template actions' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Use', 'Edit', 'Archive']);
  });

  it('shows the text the server stored, not what was typed', async () => {
    let stored = template;
    server.use(
      http.get('/api/v1/session-templates', () =>
        HttpResponse.json({ items: [stored], total: 1, limit: 50, offset: 0 }),
      ),
      http.patch('/api/v1/session-templates/:id', () => {
        // The server strips invisible characters at save.
        stored = { ...stored, name: 'Triage pulito' };
        return HttpResponse.json(stored);
      }),
    );
    const { user } = renderSessions('/sessions/templates', { backend: backend() });
    await user.click(await screen.findByRole('button', { name: 'Edit' }));
    const dialog = within(await screen.findByRole('dialog'));
    await user.type(dialog.getByRole('textbox', { name: 'Name' }), '\u200Bpulito');
    await user.click(dialog.getByRole('button', { name: 'Save' }));
    expect(await screen.findByRole('heading', { name: 'Triage pulito' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Edit' }));
    expect(
      within(await screen.findByRole('dialog')).getByRole('textbox', { name: 'Name' }),
    ).toHaveValue('Triage pulito');
  });

  it('offers the same actions by right click on a card of a new session', async () => {
    serveTemplates();
    const { user } = renderSessions('/sessions/new', { backend: backend() });
    const card = await screen.findByRole('button', { name: /Primo esame/ });
    await user.pointer({ keys: '[MouseRight]', target: card });
    const menu = await screen.findByRole('menu', { name: 'Template actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Use' })).toBeInTheDocument();
  });

  it('creates from a template, says what was dropped and does not send the question', async () => {
    serveTemplates();
    const sent: unknown[] = [];
    const created = makeSession({
      id: 's-new',
      title: 'Triage',
      instructions: 'Rispondi per punti',
    });
    const { user } = renderSessions('/sessions/new?model=t1', { backend: backend() });
    server.use(
      http.post('/api/v1/sessions', async ({ request }) => {
        sent.push(await request.json());
        return HttpResponse.json(
          {
            ...created,
            template: {
              template_id: 't1',
              first_message: 'Che cosa è successo?',
              collections_dropped: 2,
              pins_unavailable: 0,
              pins_not_allowed: 0,
              pins_over_limit: 0,
            },
          },
          { status: 201 },
        );
      }),
      http.get('/api/v1/sessions/s-new', () => HttpResponse.json(created)),
      http.get('/api/v1/sessions/s-new/messages', () =>
        HttpResponse.json({ items: [], total: 0, limit: 200, offset: 0 }),
      ),
      http.post('/api/v1/sessions/s-new/messages', () => {
        sent.push('message');
        return new HttpResponse(null, { status: 500 });
      }),
    );
    const create = await screen.findByRole('button', { name: 'Create session from template' });
    await waitFor(() => expect(create).toBeEnabled());
    await user.click(create);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(await screen.findByText('Collections no longer available: 2.')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole('textbox', { name: /question|message/i })).toHaveValue(
        'Che cosa è successo?',
      ),
    );
    expect(sent).toEqual([
      { title: 'Triage', provider: 'claude', model: 'claude-test', template_id: 't1' },
    ]);
    await user.click(
      screen.getByRole('button', { name: 'Show the session template instructions' }),
    );
    expect(
      within(await screen.findByRole('dialog')).getByText('Rispondi per punti'),
    ).toBeInTheDocument();
  });
});

describe('template dialog menus', () => {
  it('offers remove on a pinned document', async () => {
    server.use(
      http.get('/api/v1/session-templates', () =>
        HttpResponse.json({
          items: [{ ...template, pinned_documents: [{ document_id: 'd1', title: 'Guida VPN' }] }],
          total: 1,
          limit: 50,
          offset: 0,
        }),
      ),
    );
    const { user } = renderSessions('/sessions/templates', { backend: backend() });
    await user.click(await screen.findByRole('button', { name: 'Edit' }));
    const pin = await screen.findByRole('button', { name: 'Remove “Guida VPN”' });
    fireEvent.contextMenu(pin);
    await screen.findByRole('menu');
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Remove “Guida VPN”',
    ]);
  });
});
