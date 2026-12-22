import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it } from 'vitest';
import type { Provider } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { ALL_PERMISSIONS, errorBody, makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { server } from '../../test/server';

const MEMBER = ['sessions.use', 'documents.read_shared'];
const MANAGER = [...MEMBER, 'providers.manage'];

const SECRET_KEY = 'sk-live-THIS-MUST-NEVER-BE-SHOWN-123';
const SERVICE_ACCOUNT = JSON.stringify({
  type: 'service_account',
  client_email: 'svc@proj.iam.gserviceaccount.com',
  private_key: 'PRIVATE-KEY-MATERIAL-XYZ',
});

const collection = (id: string, name: string, allowed: string[]) => ({
  id,
  name,
  description: '',
  allowed_providers: allowed,
  document_count: 3,
  archived_at: null,
  created_at: '2026-01-01T10:00:00Z',
  updated_at: '2026-01-01T10:00:00Z',
});

interface Call {
  method: string;
  path: string;
  body: unknown;
}

function managerView(provider: Provider): Provider {
  return {
    base_url: null,
    settings: {},
    setting_keys: [],
    key_unreadable: false,
    ...provider,
  };
}

interface Setup {
  providers: Provider[];
  calls: Call[];
  patchStatus?: { status: number; code: string };
  modelsStatus?: number;
  testResult?: { status: string; detail: string; checked_at: string | null };
  throttle?: boolean;
}

const setup: Setup = { providers: [], calls: [] };

function install(permissions: string[], providers: Provider[], extra: Partial<Setup> = {}) {
  setup.providers = providers;
  setup.calls = [];
  delete setup.patchStatus;
  delete setup.modelsStatus;
  delete setup.testResult;
  delete setup.throttle;
  Object.assign(setup, extra);
  mockAuthServer(makeMe({ permissions }));
  server.use(
    http.get('/api/v1/providers', () => HttpResponse.json(setup.providers)),
    http.get('/api/v1/usage/prices', () => HttpResponse.json({ items: [], currency: 'EUR' })),
    http.get('/api/v1/usage/budgets', () => HttpResponse.json({ items: [], currency: 'EUR' })),
    http.get('/api/v1/collections', () =>
      HttpResponse.json([
        collection('c1', 'Runbook SOC', ['claude']),
        collection('c2', 'Incidenti', ['claude', 'local']),
      ]),
    ),
    http.get('/api/v1/providers/:id/models', ({ params, request }) => {
      setup.calls.push({
        method: 'GET',
        path: `/providers/${String(params['id'])}/models`,
        body: null,
      });
      void request;
      if (setup.modelsStatus) {
        return HttpResponse.json(errorBody('provider_unavailable'), {
          status: setup.modelsStatus,
        });
      }
      return HttpResponse.json([
        { id: 'claude-test-1', display_name: 'Claude Test', context_window: 200000 },
      ]);
    }),
    http.patch('/api/v1/providers/:id', async ({ params, request }) => {
      const body = (await request.json()) as Record<string, unknown>;
      setup.calls.push({ method: 'PATCH', path: `/providers/${String(params['id'])}`, body });
      if (setup.patchStatus) {
        return HttpResponse.json(errorBody(setup.patchStatus.code), {
          status: setup.patchStatus.status,
        });
      }
      const index = setup.providers.findIndex((p) => p.id === params['id']);
      const current = setup.providers[index]!;
      const next: Provider = { ...current };
      if (typeof body['enabled'] === 'boolean') next.enabled = body['enabled'];
      if ('base_url' in body) next.base_url = (body['base_url'] as string) || null;
      if (body['settings']) next.settings = body['settings'] as Record<string, unknown>;
      if ('api_key' in body) {
        next.key_source = body['api_key'] ? 'database' : null;
        next.configured = Boolean(body['api_key']);
      }
      setup.providers[index] = next;
      return HttpResponse.json(next);
    }),
    http.post('/api/v1/providers/:id/test', ({ params }) => {
      setup.calls.push({
        method: 'POST',
        path: `/providers/${String(params['id'])}/test`,
        body: null,
      });
      if (setup.throttle) {
        return HttpResponse.json(
          {
            detail: {
              code: 'too_many_requests',
              message: 'tested a moment ago',
              last: { status: 'degraded', detail: 'slow', checked_at: '2026-12-21T10:19:00Z' },
            },
          },
          { status: 429, headers: { 'Retry-After': '10' } },
        );
      }
      return HttpResponse.json(
        setup.testResult ?? { status: 'ok', detail: '', checked_at: '2026-12-21T10:20:00Z' },
      );
    }),
  );
}

const claude = makeProvider({
  id: 'claude',
  display_name: 'Claude',
  health: { status: 'ok', detail: '', checked_at: '2026-12-21T10:00:00Z' },
});
const local = makeProvider({
  id: 'local',
  display_name: 'Locale',
  kind: 'openai_compatible',
  requires_key: false,
  allows_custom_base_url: true,
  configured: true,
  key_source: null,
  health: { status: 'degraded', detail: 'slow', checked_at: '2026-12-21T10:00:00Z' },
});
const gemini = makeProvider({
  id: 'gemini',
  display_name: 'Gemini',
  kind: 'gemini',
  credential: 'service_account',
  enabled: false,
  configured: false,
  key_source: null,
  health: { status: 'unknown', detail: 'Disabled', checked_at: null },
});

function card(name: string) {
  return within(screen.getByRole('article', { name }));
}

describe('Modelli: member view', () => {
  beforeEach(() => install(MEMBER, [claude, local, gemini]));

  it('lists providers with kind, written state, last check and the collections that allow them', async () => {
    renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude', level: 2 });
    const c = card('Claude');
    expect(c.getByText('Operativo')).toBeInTheDocument();
    expect(c.getByText('dall’ambiente del server')).toBeInTheDocument();
    expect(c.getByRole('link', { name: /Runbook SOC/ })).toHaveAttribute('href', '/risorse?c=c1');
    expect(c.getByRole('link', { name: /Incidenti/ })).toBeInTheDocument();
    expect(card('Locale').getByText('Degradato')).toBeInTheDocument();
    expect(card('Locale').queryByRole('link', { name: /Runbook/ })).toBeNull();
    expect(card('Locale').getByRole('link', { name: /Incidenti/ })).toBeInTheDocument();
    const g = card('Gemini');
    expect(g.getByText('Disattivato')).toBeInTheDocument();
    expect(g.getByText('Nessuna collezione ammette questo provider.')).toBeInTheDocument();
    expect(g.getByText('mai')).toBeInTheDocument();
  });

  it('shows the switch disabled and no menu to a reader', async () => {
    const { user } = renderApp('/modelli');
    const article = (await screen.findByRole('heading', { name: 'Claude' })).closest('section')!;
    expect(within(article).getByRole('switch', { name: 'Attivo' })).toBeDisabled();
    await user.pointer({ keys: '[MouseRight]', target: article });
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('offers no configuration to a reader', async () => {
    renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    expect(screen.queryByRole('button', { name: /Configura/ })).toBeNull();
  });

  it('shows the number of models on each enabled card without opening the list', async () => {
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    const asked = () => setup.calls.filter((c) => c.path === '/providers/claude/models');
    await waitFor(() => expect(asked()).toHaveLength(1));
    const count = () => card('Claude').getByText('Modelli').nextElementSibling;
    await waitFor(() => expect(count()).toHaveTextContent(/^\d+$/));
    expect(screen.queryByText('claude-test-1')).toBeNull();
    await user.click(card('Claude').getByRole('button', { name: 'Mostra i modelli' }));
    expect(await screen.findByText('claude-test-1')).toBeInTheDocument();
    expect(screen.getByText(/contesto 200\.000 token/)).toBeInTheDocument();
    expect(asked()).toHaveLength(1);
  });

  it('writes a dash for the count when the request fails', async () => {
    setup.modelsStatus = 502;
    renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    await waitFor(() =>
      expect(card('Claude').getByText('Modelli').nextElementSibling).toHaveTextContent('—'),
    );
  });

  it('says so when the provider cannot be reached', async () => {
    setup.modelsStatus = 502;
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(card('Claude').getByRole('button', { name: 'Mostra i modelli' }));
    expect(await screen.findByText(/Provider non raggiungibile/)).toBeInTheDocument();
  });

  it('says so when the provider is not usable', async () => {
    setup.modelsStatus = 409;
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Gemini' });
    await user.click(card('Gemini').getByRole('button', { name: 'Mostra i modelli' }));
    expect(await screen.findByText(/non è utilizzabile/)).toBeInTheDocument();
  });
});

describe('Modelli: manager view', () => {
  beforeEach(() =>
    install(
      [...MANAGER, 'collections.manage'],
      [
        managerView(claude),
        managerView({
          ...local,
          settings: { strip_reasoning: true },
          setting_keys: ['strip_reasoning'],
        }),
        managerView({
          ...gemini,
          enabled: true,
          settings: { project: 'old-proj', location: 'europe-west4' },
          setting_keys: ['project', 'location', 'use_adc'],
        }),
      ],
    ),
  );

  async function openDrawer(user: ReturnType<typeof renderApp>['user'], name: string) {
    await screen.findByRole('heading', { name });
    await user.click(screen.getByRole('button', { name: `Configura ${name}` }));
    return within(await screen.findByRole('dialog'));
  }

  it('sets a key write-only: never prefilled, cleared after submit, never in the cache or the page', async () => {
    const { user, client } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    const field = drawer.getByLabelText('Nuova chiave API');
    expect(field).toHaveAttribute('type', 'password');
    expect(field).toHaveValue('');
    await user.type(field, SECRET_KEY);
    await user.click(drawer.getByRole('button', { name: 'Salva la chiave' }));
    await screen.findByText('Chiave salvata.');

    expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ api_key: SECRET_KEY });
    expect(drawer.getByLabelText('Nuova chiave API')).toHaveValue('');
    expect(document.body.textContent).not.toContain(SECRET_KEY);
    expect(
      JSON.stringify(
        client
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain(SECRET_KEY);
    expect(
      JSON.stringify(
        client
          .getQueryCache()
          .getAll()
          .map((q) => q.queryKey),
      ),
    ).not.toContain(SECRET_KEY);
    expect(drawer.getByText('È salvata una chiave in MAGI.')).toBeInTheDocument();
  });

  it('shows a refused key as a written message that does not quote it', async () => {
    setup.patchStatus = { status: 422, code: 'invalid_credentials' };
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    await user.type(drawer.getByLabelText('Nuova chiave API'), SECRET_KEY);
    await user.click(drawer.getByRole('button', { name: 'Salva la chiave' }));
    expect(await drawer.findByText(/Credenziali non valide/)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain(SECRET_KEY);
    expect(drawer.getByLabelText('Nuova chiave API')).toHaveValue('');
  });

  it('removes the stored key after a confirmation', async () => {
    install(MANAGER, [managerView({ ...claude, key_source: 'database' })]);
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    await user.click(drawer.getByRole('button', { name: 'Rimuovi la chiave salvata' }));
    const confirm = within(screen.getAllByRole('dialog')[1]!);
    await user.click(confirm.getByRole('button', { name: 'Rimuovi la chiave salvata' }));
    await waitFor(() =>
      expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ api_key: '' }),
    );
  });

  it('asks before disabling a provider, and enables again without asking', async () => {
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    await user.click(drawer.getByRole('switch', { name: /^Provider attivo/ }));
    const confirm = within(screen.getAllByRole('dialog')[1]!);
    expect(confirm.getByText(/non potranno più ricevere risposte/)).toBeInTheDocument();
    expect(setup.calls.filter((c) => c.method === 'PATCH')).toHaveLength(0);
    await user.click(confirm.getByRole('button', { name: 'Disattiva' }));
    await waitFor(() =>
      expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ enabled: false }),
    );
    await waitFor(() => expect(screen.getAllByRole('dialog')).toHaveLength(1));
    await user.click(
      within(screen.getByRole('dialog')).getByRole('switch', { name: /^Provider attivo/ }),
    );
    await waitFor(() =>
      expect(setup.calls.filter((c) => c.method === 'PATCH').pop()?.body).toEqual({
        enabled: true,
      }),
    );
  });

  it('configures Gemini: JSON checked in the browser without echo, settings kept whole', async () => {
    const { user, client } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Gemini');
    const area = drawer.getByLabelText('File JSON dell’account di servizio');
    expect(area).toHaveValue('');

    await user.type(area, 'not-json PRIVATE-KEY-MATERIAL-XYZ');
    await user.click(drawer.getByRole('button', { name: 'Salva l’account di servizio' }));
    expect(await drawer.findByText('Il testo non è un JSON valido.')).toBeInTheDocument();
    expect(drawer.getByText('Il testo non è un JSON valido.').textContent).not.toContain(
      'PRIVATE-KEY',
    );
    expect(setup.calls.filter((c) => c.method === 'PATCH')).toHaveLength(0);

    await user.clear(area);
    await user.click(area);
    await user.paste(SERVICE_ACCOUNT);
    await user.click(drawer.getByRole('button', { name: 'Salva l’account di servizio' }));
    await screen.findByText('Account di servizio salvato.');
    expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
      api_key: SERVICE_ACCOUNT,
    });
    expect(drawer.getByLabelText('File JSON dell’account di servizio')).toHaveValue('');
    expect(document.body.textContent).not.toContain('PRIVATE-KEY-MATERIAL-XYZ');
    expect(
      JSON.stringify(
        client
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain('PRIVATE-KEY-MATERIAL-XYZ');

    const project = drawer.getByLabelText('Progetto Google Cloud');
    expect(project).toHaveValue('old-proj');
    await user.clear(project);
    await user.type(project, 'new-proj');
    await user.click(drawer.getByRole('switch', { name: /credenziali predefinite/ }));
    await user.click(drawer.getByRole('button', { name: 'Salva le impostazioni' }));
    await screen.findByText('Impostazioni salvate.');
    expect(setup.calls.filter((c) => c.method === 'PATCH').pop()?.body).toEqual({
      settings: { project: 'new-proj', location: 'europe-west4', use_adc: true },
    });
  });

  it.each([
    ['invalid_settings', 422, /Impostazioni non valide/],
    ['permission_denied', 403, /richiede il permesso di gestione delle collezioni/],
    ['provider_not_found', 404, /non esiste più/],
  ])('explains the error %s', async (code, status, text) => {
    setup.patchStatus = { status, code };
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Gemini');
    await user.click(drawer.getByRole('button', { name: 'Salva le impostazioni' }));
    expect(await drawer.findByRole('alert')).toHaveTextContent(text);
  });

  it('explains the AT Field implication of the base URL and saves it', async () => {
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Locale');
    expect(drawer.getByText(/confine dell’AT Field/)).toBeInTheDocument();
    expect(drawer.getAllByText(/permesso di gestione delle collezioni/).length).toBeGreaterThan(0);
    await user.type(drawer.getByLabelText('Indirizzo base'), 'http://ollama:11434/v1');
    await user.click(drawer.getByRole('button', { name: 'Salva l’indirizzo' }));
    await screen.findByText('Indirizzo salvato.');
    expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
      base_url: 'http://ollama:11434/v1',
    });
  });

  it('offers no base URL for a cloud provider', async () => {
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    expect(drawer.queryByLabelText('Indirizzo base')).toBeNull();
    expect(drawer.queryByRole('switch', { name: /Nascondi il ragionamento/ })).toBeNull();
  });

  it('switches strip_reasoning for an OpenAI-compatible provider, keeping the other settings', async () => {
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Locale');
    const toggle = drawer.getByRole('switch', { name: /^Nascondi il ragionamento dalle risposte/ });
    expect(toggle).toBeChecked();
    await user.click(toggle);
    await screen.findByText('Impostazione salvata.');
    expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
      settings: { strip_reasoning: false },
    });
  });

  it('switches a provider on the card, asking before turning it off', async () => {
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    const toggle = card('Claude').getByRole('switch', { name: 'Attivo' });
    expect(toggle).toBeChecked();
    await user.click(toggle);
    const confirm = within(await screen.findByRole('dialog'));
    expect(setup.calls.filter((c) => c.method === 'PATCH')).toHaveLength(0);
    await user.click(confirm.getByRole('button', { name: 'Disattiva' }));
    await waitFor(() =>
      expect(setup.calls.find((c) => c.method === 'PATCH')?.body).toEqual({ enabled: false }),
    );
    await waitFor(() =>
      expect(card('Claude').getByRole('switch', { name: 'Non attivo' })).not.toBeChecked(),
    );
    await user.click(card('Claude').getByRole('switch', { name: 'Non attivo' }));
    await waitFor(() =>
      expect(setup.calls.filter((c) => c.method === 'PATCH').pop()?.body).toEqual({
        enabled: true,
      }),
    );
  });

  it('tests the connection from the card', async () => {
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(card('Claude').getByRole('button', { name: 'Prova Claude' }));
    expect(await card('Claude').findByRole('status', { name: 'Esito' })).toBeInTheDocument();
    expect(
      setup.calls.some((c) => c.method === 'POST' && c.path === '/providers/claude/test'),
    ).toBe(true);
  });

  it('opens the provider menu with right click and Shift+F10, and configures from it', async () => {
    const { user } = renderApp('/modelli');
    const article = (await screen.findByRole('heading', { name: 'Claude' })).closest('section')!;
    await user.pointer({ keys: '[MouseRight]', target: article });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul provider' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['Configura', 'Prova', 'Disattiva']);
    await user.keyboard('{Escape}');
    article.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Configura' }));
    expect(await screen.findByRole('dialog', { name: 'Configura Claude' })).toBeInTheDocument();
  });

  it('runs the connection test and shows the result', async () => {
    setup.testResult = {
      status: 'down',
      detail: 'connection refused',
      checked_at: '2026-12-21T10:30:00Z',
    };
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    await user.click(drawer.getByRole('button', { name: 'Verifica connessione' }));
    const result = await drawer.findByRole('status', { name: 'Esito' });
    expect(result).toHaveTextContent('Fermo');
    expect(result).toHaveTextContent('connection refused');
    expect(result).toHaveTextContent('Controllato alle');
    expect(
      setup.calls.some((c) => c.method === 'POST' && c.path === '/providers/claude/test'),
    ).toBe(true);
  });

  it('on 429 asks to retry in a few seconds and shows the last known result', async () => {
    setup.throttle = true;
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    await user.click(drawer.getByRole('button', { name: 'Verifica connessione' }));
    expect(await drawer.findByText(/riprova tra qualche secondo/)).toBeInTheDocument();
    const result = drawer.getByRole('status', { name: 'Esito' });
    expect(result).toHaveTextContent('Degradato');
    expect(result).toHaveTextContent('slow');
  });

  it('explains that credentials of an allowed provider need collections.manage', async () => {
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    expect(drawer.getByText(/Sostituire o rimuovere le credenziali/)).toBeInTheDocument();
  });

  it('keeps the test disabled for a provider that is not usable', async () => {
    install(MANAGER, [managerView({ ...gemini, setting_keys: ['project'] })]);
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Gemini');
    expect(drawer.getByRole('button', { name: 'Verifica connessione' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    void user;
  });
});

describe('Modelli: failures', () => {
  it('shows the load failure with a retry', async () => {
    install(MEMBER, []);
    server.use(
      http.get('/api/v1/providers', () => HttpResponse.json(errorBody('boom'), { status: 500 })),
    );
    renderApp('/modelli');
    expect(await screen.findByText('Impossibile caricare i provider.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Riprova' })).toBeInTheDocument();
  });

  it('is not reachable without sessions.use', async () => {
    install(['providers.manage'], []);
    renderApp('/modelli');
    expect(
      await screen.findByRole('heading', { name: 'Accesso non consentito', level: 1 }),
    ).toBeInTheDocument();
  });

  it('uses the full permission fixture only for managers', () => {
    expect(ALL_PERMISSIONS).toContain('providers.manage');
  });
});

describe('Modelli: empty and unknown values', () => {
  it('shows no locality row when the server sends none', async () => {
    install(MEMBER, [{ ...claude, locality: undefined } as unknown as Provider]);
    renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude', level: 2 });
    expect(card('Claude').queryByText('Località')).toBeNull();
  });

  it('does not repeat the page title inside the empty panel', async () => {
    install(MEMBER, []);
    renderApp('/modelli');
    expect(await screen.findByText('Nessun provider disponibile.')).toBeInTheDocument();
    expect(screen.getAllByRole('heading', { name: 'Modelli' })).toHaveLength(1);
  });
});
