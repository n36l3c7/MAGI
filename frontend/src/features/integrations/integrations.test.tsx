import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { NikIntegration, Operation } from '../../api/integrations';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, page, READER_PERMISSIONS } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';
import { actionLabel, targetTypeLabel } from '../team/actionLabels';
import { settingLabel } from '../governance/settingsModel';

const ADMIN = [...ALL_PERMISSIONS, 'integrations.manage'];
const BASE = '/api/v1/integrations/nik';
const SECRET = 'nik_super_secret_value';
const FINGERPRINT = 'ab'.repeat(32);

const nik = (overrides: Partial<NikIntegration> = {}): NikIntegration => ({
  kind: 'nik',
  enabled: false,
  base_url: 'https://nik.test:8443',
  has_api_key: true,
  tlp: 'amber',
  tls_trust: 'system',
  certificate_fingerprint: null,
  service_user: {
    id: 'u2',
    username: 'svc',
    display_name: 'Servizio',
    active: true,
    missing_permissions: [],
    extra_permissions: ['users.manage'],
  },
  default_provider: null,
  default_model: null,
  add_assignee: true,
  add_followers: true,
  allow_autonomy: true,
  catalogue: {
    api_version: '1.4.0',
    fetched_at: '2026-12-23T08:00:00Z',
    operations: 2,
    unavailable: 1,
    excluded: 3,
    refresh_error: null,
  },
  last_test: null,
  updated_at: '2026-12-23T08:00:00Z',
  ...overrides,
});

const operation = (overrides: Partial<Operation> = {}): Operation => ({
  name: 'nik__get_incident',
  method: 'GET',
  path: '/api/incidents/{id}',
  title: 'Get incident',
  description: '<img src=x onerror=alert(1)> Read one incident.',
  tags: ['incidents'],
  kind: 'read',
  declared_kind: 'read',
  destructive: false,
  declared_destructive: false,
  loosened: [],
  needs_review: false,
  pinned: true,
  available: true,
  unavailable_reason: null,
  enabled: false,
  force_write: false,
  safe: false,
  safe_outdated: false,
  ...overrides,
});

const operations = [
  operation(),
  operation({
    name: 'nik__add_note',
    method: 'POST',
    title: 'Add note',
    kind: 'write',
    declared_kind: 'write',
    loosened: ['pattern'],
    needs_review: true,
  }),
  operation({
    name: 'nik__upload',
    method: 'POST',
    title: 'Upload sample',
    kind: 'write',
    tags: ['evidence'],
    available: false,
    unavailable_reason: 'multipart body',
  }),
];

interface Options {
  integration?: NikIntegration | null;
  permissions?: string[];
}

function open({ integration = nik(), permissions = ADMIN }: Options = {}) {
  const calls: [string, unknown][] = [];
  let current = integration;
  const body = async (request: Request) => (await request.json().catch(() => null)) as unknown;
  mockAuthServer(makeMe({ permissions }));
  server.use(
    http.get(BASE, () => HttpResponse.json(current)),
    http.patch(BASE, async ({ request }) => {
      const sent = (await request.json()) as Record<string, unknown>;
      calls.push(['PATCH', sent]);
      const { api_key, ...rest } = sent;
      current = { ...(current ?? nik()), ...rest, ...(api_key ? { has_api_key: true } : {}) };
      return HttpResponse.json(current);
    }),
    http.post(`${BASE}/probe`, () =>
      HttpResponse.json({
        base_url: 'https://nik.test:8443',
        fingerprint: FINGERPRINT,
        subject: 'CN=nik.test',
        issuer: 'CN=nik.test',
        names: ['nik.test'],
        not_before: '2026-01-01T00:00:00Z',
        not_after: '2027-01-01T00:00:00Z',
        trusted: false,
      }),
    ),
    http.post(`${BASE}/test`, () => {
      const outcome = {
        ok: false,
        checks: [
          { name: 'tls' as const, ok: true, error: null },
          { name: 'health' as const, ok: true, error: null },
          { name: 'account' as const, ok: false, error: 'http_401' },
          { name: 'openapi' as const, ok: true, error: null },
        ],
        account: { username: 'magi', display_name: 'MAGI bot', roles: ['analyst'] },
        api_version: '1.4.0',
        operations: 212,
        at: '2026-12-23T09:00:00Z',
      };
      current = { ...current!, last_test: outcome };
      return HttpResponse.json(outcome);
    }),
    http.post(`${BASE}/refresh`, () =>
      HttpResponse.json({
        operations: 3,
        added: { count: 1, names: ['nik__new_thing'] },
        removed: { count: 0, names: [] },
        changed: { count: 1, names: ['nik__add_note'] },
        needs_review: { count: 1, names: ['nik__add_note'] },
      }),
    ),
    http.get(`${BASE}/operations`, ({ request }) => {
      calls.push(['GET operations', new URL(request.url).search]);
      return HttpResponse.json({
        ...page(operations),
        tags: [
          { tag: 'evidence', operations: 1, enabled: 0 },
          { tag: 'incidents', operations: 2, enabled: 0 },
        ],
        enabled: 0,
        available: 2,
        needs_review: 1,
        excluded: 3,
      });
    }),
    http.patch(`${BASE}/operations/:name`, async ({ request, params }) => {
      calls.push([`PATCH ${String(params['name'])}`, await body(request)]);
      return HttpResponse.json(operation());
    }),
    http.post(`${BASE}/operations/bulk`, async ({ request }) => {
      calls.push(['BULK', await body(request)]);
      return HttpResponse.json({ matched: 1, changed: 1, needs_review: 0 });
    }),
    http.get(`${BASE}/accounts`, ({ request }) => {
      const one = new URL(request.url).searchParams.get('user_id');
      if (one) {
        calls.push(['RECHECK', one]);
        return HttpResponse.json(
          page([
            {
              user_id: one,
              username: 'user2',
              display_name: 'Persona 2',
              active: true,
              external_username: 'ricontrollata',
              mapped: true,
              state: 'exists',
              is_service_user: false,
            },
          ]),
        );
      }
      return HttpResponse.json(
        page(
          (['exists', 'missing', 'disabled', 'unknown'] as const).map((state, i) => ({
            user_id: `u${i + 1}`,
            username: `user${i + 1}`,
            display_name: `Persona ${i + 1}`,
            active: true,
            external_username: `user${i + 1}`,
            mapped: false,
            state,
            is_service_user: i === 1,
          })),
        ),
      );
    }),
    http.put(`${BASE}/accounts/:id`, async ({ request, params }) => {
      calls.push([`PUT ${String(params['id'])}`, await body(request)]);
      return HttpResponse.json({});
    }),
    http.get(`${BASE}/service-user-candidates`, () =>
      HttpResponse.json(
        page([
          {
            id: 'u3',
            username: 'bot',
            display_name: 'Automa',
            active: true,
            missing_permissions: ['integrations.nik.use'],
            extra_permissions: [],
          },
        ]),
      ),
    ),
    http.patch('/api/v1/tools/:name', async ({ request, params }) => {
      calls.push([`TOOL ${String(params['name'])}`, await body(request)]);
      return HttpResponse.json({});
    }),
    http.get('/api/v1/tlp-policy', () =>
      HttpResponse.json({
        clear: 'any',
        green: 'any',
        amber: 'trusted',
        amber_strict: 'local',
        red: 'local',
      }),
    ),
    http.get('/api/v1/providers', () => HttpResponse.json([])),
  );
  return { ...renderApp('/stato/integrazioni'), calls };
}

const sent = (calls: [string, unknown][], kind: string) =>
  calls.filter(([name]) => name === kind).map(([, value]) => value);

describe('integrations tab', () => {
  it('is offered only with integrations.manage', async () => {
    mockAuthServer(makeMe({ permissions: READER_PERMISSIONS }));
    const { router } = renderApp('/stato/integrazioni');
    await waitFor(() => expect(router.state.location.pathname).toBeDefined());
    expect(screen.queryByRole('tab', { name: 'Integrazioni' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Indirizzo di Nik')).not.toBeInTheDocument();
  });

  it('creates the integration and never shows the key again', async () => {
    const { user, calls } = open({ integration: null });
    await user.click(await screen.findByRole('button', { name: 'Salva' }));
    expect(screen.getByText('Scrivi l’indirizzo di Nik.')).toBeInTheDocument();
    await user.type(screen.getByLabelText('Indirizzo di Nik'), 'https://nik.test:8443');
    const key = screen.getByLabelText('Chiave API');
    expect(key).toHaveAttribute('type', 'password');
    await user.type(key, SECRET);
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    expect(await screen.findByText('Chiave salvata in MAGI')).toBeInTheDocument();
    expect(sent(calls, 'PATCH')).toEqual([
      { base_url: 'https://nik.test:8443', tlp: 'amber', api_key: SECRET },
    ]);
    expect(screen.getByLabelText('Chiave API')).toHaveValue('');
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it('empties the key field also when saving fails, with the error in Italian', async () => {
    const { user } = open();
    server.use(
      http.patch(BASE, () => HttpResponse.json(errorBody('api_key_required'), { status: 422 })),
    );
    const url = await screen.findByLabelText('Indirizzo di Nik');
    await user.type(url, '0');
    await user.type(screen.getByLabelText('Chiave API'), SECRET);
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    expect(await screen.findByText('Serve la chiave API.')).toBeInTheDocument();
    expect(screen.getByLabelText('Chiave API')).toHaveValue('');
  });

  it('explains the TLP and warns about a service user that holds too much', async () => {
    open();
    expect(
      await screen.findByText('TLP:AMBER: provider ammessi: locali e fidati.'),
    ).toBeInTheDocument();
    expect(screen.getByText(/Ha più permessi di quelli che servono/)).toBeInTheDocument();
    expect(screen.getByText('Gestire i membri')).toBeInTheDocument();
  });

  it('accepts a certificate only after showing it with a warning', async () => {
    const { user, calls } = open();
    await user.click(await screen.findByRole('button', { name: 'Controlla il certificato' }));
    expect(await screen.findByText(FINGERPRINT)).toBeInTheDocument();
    expect(screen.getAllByText('CN=nik.test').length).toBeGreaterThan(0);
    await user.click(screen.getByRole('button', { name: 'Accetta questo certificato' }));
    const dialog = screen.getByRole('dialog', { name: 'Accettare questo certificato?' });
    expect(dialog.querySelector('[data-hazard]')).not.toBeNull();
    expect(within(dialog).getByRole('alert')).toHaveTextContent('riceve la chiave API');
    expect(sent(calls, 'PATCH')).toEqual([]);
    await user.click(within(dialog).getByRole('button', { name: 'Accetta' }));
    await waitFor(() =>
      expect(sent(calls, 'PATCH')).toEqual([
        { tls_trust: 'pinned', certificate_fingerprint: FINGERPRINT },
      ]),
    );
  });

  it('shows what the connection test found', async () => {
    const { user } = open();
    await user.click(await screen.findByRole('button', { name: 'Prova connessione' }));
    const panel = await screen.findByRole('region', { name: 'Esito della prova' });
    expect(panel).toHaveTextContent('Account della chiave: non riuscito');
    expect(panel).toHaveTextContent('Nik ha risposto con errore 401.');
    expect(panel).toHaveTextContent('MAGI bot (magi)');
    expect(panel).toHaveTextContent('analyst');
    expect(panel).toHaveTextContent('212');
  });

  it('has a context menu on the card', async () => {
    open();
    fireEvent.contextMenu(await screen.findByRole('group', { name: 'Nik' }));
    const menu = screen.getByRole('menu', { name: 'Azioni sull’integrazione' });
    for (const name of ['Prova connessione', 'Attiva l’integrazione', 'Rimuovi l’integrazione']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
  });
});

describe('Nik operations', () => {
  it('groups by tag, renders Nik text as text and keeps unavailable ones off', async () => {
    open();
    const group = await screen.findByRole('region', { name: 'incidents' });
    expect(group).toHaveTextContent('incidents · 0 attive su 2');
    expect(group).toHaveTextContent('<img src=x onerror=alert(1)> Read one incident.');
    expect(document.querySelector('img[src="x"]')).toBeNull();
    const evidence = screen.getByRole('region', { name: 'evidence' });
    expect(evidence).toHaveTextContent('Non disponibile: multipart body');
    expect(within(evidence).getByRole('switch', { name: 'Attivo: nik__upload' })).toBeDisabled();
  });

  it('enables one, and in bulk only what reads', async () => {
    const { user, calls } = open();
    await user.click(await screen.findByRole('switch', { name: 'Attivo: nik__get_incident' }));
    await user.click(screen.getByRole('button', { name: 'Abilita tutte le letture' }));
    await user.click(screen.getByRole('button', { name: 'Disattiva il gruppo «incidents»' }));
    await user.click(
      screen.getByRole('button', { name: 'Attiva le letture del gruppo «incidents»' }),
    );
    await waitFor(() =>
      expect(sent(calls, 'BULK')).toEqual([
        { enabled: true, kind: 'read' },
        { enabled: false, tag: 'incidents' },
        { enabled: true, kind: 'read', tag: 'incidents' },
      ]),
    );
    expect(sent(calls, 'PATCH nik__get_incident')).toEqual([{ enabled: true }]);
  });

  it('flags what Nik validates and what has to be looked at again', async () => {
    const { user, calls } = open();
    const group = await screen.findByRole('region', { name: 'incidents' });
    expect(group).toHaveTextContent('validata da Nik');
    expect(group).toHaveTextContent('Controllato solo da Nik: pattern');
    expect(within(group).getByText('da rivedere')).toBeInTheDocument();
    expect(screen.getByText(/1 da rivedere/)).toBeInTheDocument();
    await user.click(screen.getByRole('combobox', { name: 'Revisione' }));
    await user.click(screen.getByRole('option', { name: 'Solo da rivedere' }));
    await waitFor(() =>
      expect(sent(calls, 'GET operations').at(-1)).toContain('needs_review=true'),
    );
  });

  it('keeps the declared destructive mark fixed', async () => {
    open();
    server.use(
      http.get(`${BASE}/operations`, () =>
        HttpResponse.json({
          ...page([operation({ destructive: true, declared_destructive: true, kind: 'write' })]),
          tags: [],
          enabled: 0,
          available: 1,
          needs_review: 0,
          excluded: 0,
        }),
      ),
    );
    expect(
      await screen.findByRole('switch', { name: 'Distruttivo: nik__get_incident' }),
    ).toBeDisabled();
  });

  it('marks tools as the Strumenti tab does', async () => {
    const { user, calls } = open();
    await user.click(
      await screen.findByRole('switch', { name: 'Sicuro (senza conferma): nik__add_note' }),
    );
    const dialog = await screen.findByRole('dialog', { name: /come sicuro/ });
    await user.click(within(dialog).getByRole('button', { name: 'Segna come sicuro' }));
    await waitFor(() => expect(sent(calls, 'TOOL nik__add_note')).toEqual([{ safe: true }]));
  });

  it('shows what a refresh changed', async () => {
    const { user } = open();
    await user.click(await screen.findByRole('button', { name: 'Aggiorna da Nik' }));
    expect(await screen.findByRole('region', { name: 'Aggiunte (1)' })).toHaveTextContent(
      'nik__new_thing',
    );
    expect(screen.getByRole('region', { name: /Cambiate \(1\)/ })).toHaveTextContent(
      'nik__add_note',
    );
    expect(screen.getByRole('region', { name: 'Spente, da ricontrollare (1)' })).toHaveTextContent(
      'nik__add_note',
    );
    expect(screen.queryByRole('region', { name: /Rimosse/ })).not.toBeInTheDocument();
  });

  it('sends the filters to the server', async () => {
    const { user, calls } = open();
    await user.type(await screen.findByLabelText('Cerca tra le operazioni'), 'note');
    await waitFor(() => expect(sent(calls, 'GET operations').at(-1)).toContain('q=note'));
  });

  it('has context menus on rows and group headers', async () => {
    open();
    fireEvent.contextMenu(await screen.findByText('Add note'));
    const rows = screen.getByRole('menu', { name: 'Azioni sull’operazione' });
    for (const name of ['Attiva', 'Segna come sicuro', 'Copia il nome']) {
      expect(await within(rows).findByRole('menuitem', { name })).toBeInTheDocument();
    }
    fireEvent.keyDown(rows, { key: 'Escape' });
    fireEvent.contextMenu(screen.getByRole('heading', { name: /incidents ·/ }));
    const group = screen.getByRole('menu', { name: 'Azioni sul gruppo' });
    for (const name of [
      'Attiva le letture del gruppo',
      'Disattiva il gruppo',
      'Mostra solo questo gruppo',
    ]) {
      expect(within(group).getByRole('menuitem', { name })).toBeInTheDocument();
    }
  });
});

describe('Nik accounts', () => {
  it('shows every state and edits a name inline', async () => {
    const { user, calls } = open();
    const table = await screen.findByRole('table', { name: /account in Nik/ });
    for (const state of ['presente', 'mancante', 'disattivato', 'sconosciuto']) {
      expect(within(table).getByText(state)).toBeInTheDocument();
    }
    await user.click(
      within(table).getByRole('button', { name: 'Modifica il nome in Nik di Persona 2' }),
    );
    const input = within(table).getByLabelText('Nome in Nik di Persona 2');
    await user.clear(input);
    await user.type(input, 'p.due');
    await user.click(within(table).getByRole('button', { name: 'Salva nome' }));
    await waitFor(() => expect(sent(calls, 'PUT u2')).toEqual([{ external_username: 'p.due' }]));
  });

  it('has a context menu on each row', async () => {
    open();
    const table = await screen.findByRole('table', { name: /account in Nik/ });
    fireEvent.contextMenu(within(table).getByText('Persona 1'));
    const menu = screen.getByRole('menu', { name: 'Azioni sull’account' });
    for (const name of ['Modifica nome', 'Ricontrolla', 'Copia il nome in Nik']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
  });
});

describe('Nik service user and recheck', () => {
  it('picks among the candidates, warns, and sends the autonomy switch', async () => {
    const { user, calls } = open();
    const autonomy = await screen.findByRole('switch', { name: /proseguono da sole/ });
    expect(autonomy).toBeChecked();
    await user.click(autonomy);
    await user.click(screen.getByRole('combobox', { name: 'Utente di servizio' }));
    await user.click(await screen.findByRole('option', { name: 'Automa (bot)' }));
    expect(screen.getByText(/Gli mancano permessi/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(sent(calls, 'PATCH')).toEqual([{ allow_autonomy: false, service_user_id: 'u3' }]),
    );
  });

  it('offers the candidates before the first setup', async () => {
    const { user } = open({ integration: null });
    await user.click(await screen.findByRole('combobox', { name: 'Utente di servizio' }));
    expect(await screen.findByRole('option', { name: 'Automa (bot)' })).toBeInTheDocument();
  });

  it('asks again about one person only', async () => {
    const { user, calls } = open();
    const table = await screen.findByRole('table', { name: /account in Nik/ });
    await user.click(within(table).getByRole('button', { name: 'Ricontrolla Persona 2' }));
    expect(await within(table).findByText('ricontrollata')).toBeInTheDocument();
    expect(sent(calls, 'RECHECK')).toEqual(['u2']);
    expect(within(table).getByText('Persona 1')).toBeInTheDocument();
  });
});

describe('labels of the integration', () => {
  it('names the audit actions, the target and the setting', () => {
    for (const action of [
      'created',
      'updated',
      'deleted',
      'probed',
      'tested',
      'refreshed',
      'account_set',
      'run_started',
      'run_stopped',
    ]) {
      expect(actionLabel(`integration.${action}`)).not.toBe(`integration.${action}`);
    }
    expect(targetTypeLabel('integration')).toBe('Integrazione');
    expect(settingLabel('public_url')).not.toBeNull();
  });
});
