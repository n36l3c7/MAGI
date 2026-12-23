import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it } from 'vitest';
import type {
  EditableSetting,
  InstanceSettings,
  ModelPrice,
  ProviderBudget,
  TlpPolicy,
  UsageReport,
} from '../../api/governance';
import type { NotificationItem } from '../../api/notifications';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { D_RUNBOOK } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';
import { frame, makeContext, makeMessage, makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { notificationText } from '../notifications/labels';
import { currentMonth } from './usageFormat';

const MEMBER = ['sessions.use', 'documents.read_shared'];
const READER = [...MEMBER, 'usage.read'];
const ADMIN = [
  ...MEMBER,
  'usage.read',
  'settings.manage',
  'providers.manage',
  'collections.manage',
];

interface Call {
  method: string;
  path: string;
  query: Record<string, string>;
  body: unknown;
}

const report = (overrides: Partial<UsageReport> = {}): UsageReport => ({
  items: [
    {
      key: '2026-12-01',
      label: '01/12/2026',
      deleted: false,
      answers: 3,
      calls: 3,
      input_tokens: 1000,
      output_tokens: 500,
      cost: '0.5',
    },
    {
      key: '2026-12-02',
      label: '02/12/2026',
      deleted: false,
      answers: 1,
      calls: 1,
      input_tokens: 4000,
      output_tokens: 2000,
      cost: null,
    },
  ],
  totals: { answers: 4, calls: 4, input_tokens: 5000, output_tokens: 2500, cost: '0.5' },
  currency: 'EUR',
  ...overrides,
});

const setting = (overrides: Partial<EditableSetting>): EditableSetting => ({
  key: 'context_token_budget',
  group: 'context',
  type: 'int',
  value: 12000,
  default: 8000,
  min: 1000,
  max: 100000,
  source: 'database',
  ...overrides,
});

const SETTINGS: InstanceSettings = {
  editable: [
    setting({}),
    setting({
      key: 'context_retrieved_limit',
      value: 10,
      default: 10,
      min: 1,
      max: 50,
      source: 'environment',
    }),
    setting({
      key: 'ocr_enabled',
      group: 'uploads',
      type: 'bool',
      value: true,
      default: true,
      min: null,
      max: null,
      source: 'environment',
    }),
    setting({
      key: 'ocr_timeout_seconds',
      group: 'uploads',
      type: 'float',
      value: 30,
      default: 30,
      min: 0,
      max: 600,
      source: 'environment',
    }),
    setting({
      key: 'currency',
      group: 'governance',
      type: 'string',
      value: 'EUR',
      default: 'EUR',
      min: null,
      max: null,
      source: 'environment',
    }),
    setting({
      key: 'mystery_knob',
      group: 'uploads',
      type: 'float',
      value: 0.5,
      default: 0.5,
      min: 0,
      max: 1,
      source: 'environment',
    }),
  ],
  readonly: [
    // A careless server might add the value: the page must never show it.
    { key: 'MAGI_SECRET_KEY', group: 'secrets', set: true, value: 'TOP-SECRET-VALUE' } as never,
    { key: 'ANTHROPIC_API_KEY', group: 'secrets', set: false },
  ],
};

interface State {
  calls: Call[];
  usage: (group: string) => UsageReport;
  settings: InstanceSettings;
  putSettings?: () => Response;
  prices: ModelPrice[];
  budgets: ProviderBudget[];
  policy: TlpPolicy;
  providers: ReturnType<typeof makeProvider>[];
}

const POLICY: TlpPolicy = {
  red: 'local',
  amber_strict: 'trusted',
  amber: 'trusted',
  green: 'any',
  clear: 'any',
};

let state: State;

/** Handlers of wave 13, to add to whatever backend the test already has. */
function governanceHandlers() {
  const record = async (request: Request) => {
    const url = new URL(request.url);
    let body: unknown = null;
    try {
      body = await request.clone().json();
    } catch {
      /* no body */
    }
    state.calls.push({
      method: request.method,
      path: url.pathname.replace('/api/v1', ''),
      query: Object.fromEntries(url.searchParams),
      body,
    });
    return body;
  };
  const group = (request: Request) => new URL(request.url).searchParams.get('group') ?? '';
  return [
    http.get('/api/v1/usage/me', async ({ request }) => {
      await record(request);
      return HttpResponse.json(state.usage(group(request)));
    }),
    http.get('/api/v1/usage/prices', async ({ request }) => {
      await record(request);
      return HttpResponse.json({ items: state.prices, currency: 'EUR' });
    }),
    http.put('/api/v1/usage/prices', async ({ request }) => {
      state.prices = (await record(request)) as ModelPrice[];
      return HttpResponse.json({ items: state.prices, currency: 'EUR' });
    }),
    http.get('/api/v1/usage/budgets', async ({ request }) => {
      await record(request);
      return HttpResponse.json({ items: state.budgets, currency: 'EUR' });
    }),
    http.put('/api/v1/usage/budgets', async ({ request }) => {
      state.budgets = (await record(request)) as ProviderBudget[];
      return HttpResponse.json({ items: state.budgets, currency: 'EUR' });
    }),
    http.get('/api/v1/usage', async ({ request }) => {
      await record(request);
      return HttpResponse.json(state.usage(group(request)));
    }),
    http.get('/api/v1/settings', async ({ request }) => {
      await record(request);
      return HttpResponse.json(state.settings);
    }),
    http.put('/api/v1/settings', async ({ request }) => {
      const body = (await record(request)) as Record<string, number>;
      if (state.putSettings) return state.putSettings();
      for (const [key, value] of Object.entries(body)) {
        const found = state.settings.editable.find((s) => s.key === key);
        if (found) Object.assign(found, { value, source: 'database' });
      }
      return HttpResponse.json(state.settings);
    }),
    http.delete('/api/v1/settings/:key', async ({ request, params }) => {
      await record(request);
      const found = state.settings.editable.find((s) => s.key === params['key']);
      if (found) Object.assign(found, { value: found.default, source: 'environment' });
      return new HttpResponse(null, { status: 204 });
    }),
    http.get('/api/v1/tlp-policy', async ({ request }) => {
      await record(request);
      return HttpResponse.json(state.policy);
    }),
    http.put('/api/v1/tlp-policy', async ({ request }) => {
      state.policy = (await record(request)) as TlpPolicy;
      return HttpResponse.json(state.policy);
    }),
  ];
}

function newState() {
  state = {
    calls: [],
    usage: () => report(),
    settings: structuredClone(SETTINGS),
    prices: [
      { provider_id: 'claude', model: 'claude-test', input_per_million: 3, output_per_million: 15 },
      { provider_id: 'local', model: 'llama', input_per_million: 0, output_per_million: 0 },
    ],
    budgets: [
      {
        provider_id: 'claude',
        monthly_limit: 100,
        warn_at_percent: 80,
        hard_stop: true,
        month_to_date: 100,
      },
      {
        provider_id: 'openai',
        monthly_limit: 100,
        warn_at_percent: 80,
        hard_stop: false,
        month_to_date: 85,
      },
      {
        provider_id: 'local',
        monthly_limit: 50,
        warn_at_percent: 80,
        hard_stop: false,
        month_to_date: 10,
      },
    ],
    policy: { ...POLICY },
    providers: [
      makeProvider({ id: 'claude', display_name: 'Claude', locality: 'external' }),
      makeProvider({ id: 'local', display_name: 'Locale', kind: 'local', locality: 'local' }),
      makeProvider({ id: 'openai', display_name: 'OpenAI', locality: 'external' }),
    ],
  };
}

function install(permissions: string[]) {
  newState();
  mockAuthServer(makeMe({ permissions }));
  server.use(
    ...governanceHandlers(),
    http.get('/api/v1/providers', () => HttpResponse.json(state.providers)),
    http.get('/api/v1/providers/:id/models', ({ params }) =>
      HttpResponse.json(
        params['id'] === 'claude'
          ? [
              { id: 'claude-test', display_name: 'Claude Test', context_window: 1000 },
              { id: 'claude-mini', display_name: 'Claude Mini', context_window: 1000 },
            ]
          : [],
      ),
    ),
    http.patch('/api/v1/providers/:id', async ({ request, params }) => {
      const body = (await request.json()) as Record<string, unknown>;
      state.calls.push({
        method: 'PATCH',
        path: `/providers/${String(params['id'])}`,
        query: {},
        body,
      });
      const found = state.providers.find((p) => p.id === params['id'])!;
      Object.assign(found, body);
      return HttpResponse.json(found);
    }),
    http.get('/api/v1/collections', () => HttpResponse.json([])),
  );
}

const tabNames = (list: HTMLElement) =>
  within(list)
    .getAllByRole('tab')
    .map((tab) => tab.textContent);
const callsTo = (method: string, path: string) =>
  state.calls.filter((c) => c.method === method && c.path === path);
const itemLabels = (menu: HTMLElement) =>
  within(menu)
    .getAllByRole('menuitem')
    .map((i) => i.firstElementChild?.textContent);

beforeEach(() => {
  newState();
});

describe('Stato tabs', () => {
  it('shows Consumi and Impostazioni only with their permission', async () => {
    install(MEMBER);
    const first = renderApp('/stato');
    expect(await screen.findByRole('link', { name: 'Vista console' })).toBeInTheDocument();
    expect(screen.queryByRole('tablist', { name: 'Sezioni dello stato' })).toBeNull();
    first.unmount();

    install(READER);
    const second = renderApp('/stato');
    expect(tabNames(await screen.findByRole('tablist', { name: 'Sezioni dello stato' }))).toEqual([
      'Stato',
      'Consumi',
    ]);
    second.unmount();

    install(['sessions.use', 'settings.manage']);
    const third = renderApp('/stato');
    expect(tabNames(await screen.findByRole('tablist', { name: 'Sezioni dello stato' }))).toEqual([
      'Stato',
      'Impostazioni',
      'Strumenti',
    ]);
    third.unmount();

    install(ADMIN);
    renderApp('/stato');
    expect(tabNames(await screen.findByRole('tablist', { name: 'Sezioni dello stato' }))).toEqual([
      'Stato',
      'Consumi',
      'Impostazioni',
      'Strumenti',
    ]);
  });

  it('refuses the routes without the permission', async () => {
    install(MEMBER);
    renderApp('/stato/consumi');
    expect(
      (await screen.findAllByRole('heading', { name: 'Accesso non consentito' })).length,
    ).toBeGreaterThan(0);
    expect(callsTo('GET', '/usage')).toHaveLength(0);
  });

  it('moves between the new tabs through the routes', async () => {
    install(ADMIN);
    const { user, router } = renderApp('/stato');
    await user.click(await screen.findByRole('tab', { name: 'Consumi' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato/consumi'));
    await user.click(screen.getByRole('tab', { name: 'Impostazioni' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato/impostazioni'));
  });
});

describe('Consumi', () => {
  it('asks for the current month by day, then regroups and changes the dates', async () => {
    install(READER);
    const { user } = renderApp('/stato/consumi');
    const month = currentMonth();
    const table = await screen.findByRole('table', { name: 'Consumi del periodo' });
    expect(callsTo('GET', '/usage')[0]!.query).toEqual({
      from: month.from,
      to: month.to,
      group: 'day',
    });
    expect(within(table).getByText('01/12/2026')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Modello' }));
    await waitFor(() => expect(callsTo('GET', '/usage').at(-1)!.query['group']).toBe('model'));
    await user.click(screen.getByRole('button', { name: 'Utente' }));
    await waitFor(() => expect(callsTo('GET', '/usage').at(-1)!.query['group']).toBe('user'));
    expect(screen.getByRole('button', { name: 'Utente' })).toHaveAttribute('aria-pressed', 'true');

    const from = screen.getByLabelText('Dal');
    await user.clear(from);
    await user.type(from, '2026-01-01');
    await waitFor(() =>
      expect(callsTo('GET', '/usage').at(-1)!.query).toMatchObject({
        from: '2026-01-01',
        group: 'user',
      }),
    );
  });

  it('shows a dash and a note where a price is missing', async () => {
    install(READER);
    state.usage = () =>
      report({
        totals: { answers: 4, calls: 4, input_tokens: 5000, output_tokens: 2500, cost: null },
      });
    renderApp('/stato/consumi');
    const totals = await screen.findByRole('list', { name: 'Totali del periodo' });
    expect(within(totals).getByText('5000')).toBeInTheDocument();
    expect(within(totals).getByText('—')).toBeInTheDocument();
    expect(within(totals).getByText('Prezzo non impostato per alcuni modelli')).toBeInTheDocument();
  });

  it('shows the cost with its currency when every price is known', async () => {
    install(READER);
    state.usage = () =>
      report({
        items: [
          {
            key: 'a',
            label: 'Claude',
            deleted: false,
            answers: 1,
            calls: 1,
            input_tokens: 1,
            output_tokens: 1,
            cost: '1.5',
          },
        ],
        totals: { answers: 1, calls: 1, input_tokens: 1, output_tokens: 1, cost: '1.5' },
      });
    renderApp('/stato/consumi');
    const totals = await screen.findByRole('list', { name: 'Totali del periodo' });
    expect(within(totals).getByText(/1,50/)).toBeInTheDocument();
    expect(within(totals).queryByText('Prezzo non impostato per alcuni modelli')).toBeNull();
  });

  it('draws one labelled bar per day, for the day grouping only', async () => {
    install(READER);
    const { user } = renderApp('/stato/consumi');
    const bars = await screen.findByRole('list', { name: 'Token per giorno' });
    expect(within(bars).getByRole('img', { name: '01/12/2026: 1500 token' })).toBeInTheDocument();
    expect(within(bars).getByRole('img', { name: '02/12/2026: 6000 token' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Provider' }));
    await waitFor(() =>
      expect(screen.queryByRole('list', { name: 'Token per giorno' })).toBeNull(),
    );
  });

  it('writes the state of each budget in words, from month_to_date', async () => {
    install(READER);
    renderApp('/stato/consumi');
    const table = await screen.findByRole('table', { name: 'Budget del mese in corso' });
    const row = (name: string) => within(table).getByRole('row', { name: new RegExp(name) });
    await waitFor(() =>
      expect(within(row('Claude')).getByText('limite raggiunto')).toBeInTheDocument(),
    );
    expect(within(row('OpenAI')).getByText('oltre la soglia di avviso')).toBeInTheDocument();
    expect(within(row('Locale')).getByText('entro il limite')).toBeInTheDocument();
  });

  it('takes the month-to-date cost from the budgets list, not from a second usage call', async () => {
    install(READER);
    renderApp('/stato/consumi');
    await screen.findByRole('table', { name: 'Budget del mese in corso' });
    expect(callsTo('GET', '/usage')).toHaveLength(1);
    expect(callsTo('GET', '/usage/budgets')).toHaveLength(1);
  });

  it('copies the values of a row from its context menu', async () => {
    install(READER);
    const { user } = renderApp('/stato/consumi');
    const table = await screen.findByRole('table', { name: 'Consumi del periodo' });
    let copied = '';
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: (text: string) => {
          copied = text;
          return Promise.resolve();
        },
      },
    });
    await user.pointer({ keys: '[MouseRight]', target: within(table).getByText('01/12/2026') });
    const menu = await screen.findByRole('menu');
    expect(itemLabels(menu)).toEqual(['Copia i valori']);
    await user.click(within(menu).getByRole('menuitem', { name: /Copia i valori/ }));
    await waitFor(() => expect(copied).toContain('01/12/2026'));
    expect(copied).toContain('\t1000\t');
  });

  it('shows an error with a retry when the report cannot be loaded', async () => {
    install(READER);
    server.use(
      http.get('/api/v1/usage', () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    renderApp('/stato/consumi');
    expect(await screen.findByText('Non riesco a caricare i consumi.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Riprova' })).toBeInTheDocument();
  });
});

describe('own usage', () => {
  it('is reachable from the user menu and asks /usage/me by day and model only', async () => {
    install(MEMBER);
    const { user, router } = renderApp('/sessioni');
    await user.click(await screen.findByRole('button', { name: 'Menu utente' }));
    await user.click(await screen.findByRole('menuitem', { name: 'I miei consumi' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/profilo/consumi'));
    expect(
      await screen.findByRole('heading', { name: 'I miei consumi', level: 1 }),
    ).toBeInTheDocument();
    await screen.findByRole('table', { name: 'Consumi del periodo' });
    expect(callsTo('GET', '/usage/me')[0]!.query['group']).toBe('day');
    expect(screen.queryByRole('button', { name: 'Utente' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Provider' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Modello' }));
    await waitFor(() => expect(callsTo('GET', '/usage/me').at(-1)!.query['group']).toBe('model'));
    expect(callsTo('GET', '/usage')).toHaveLength(0);
    expect(screen.queryByRole('heading', { name: 'Budget mensili' })).toBeNull();
  });
});

describe('Impostazioni', () => {
  const field = (name: string | RegExp) => screen.findByRole('spinbutton', { name });
  const saveContext = () =>
    screen.getByRole('button', { name: 'Salva le modifiche del gruppo Contesto' });

  it('groups the settings, shows defaults, and offers Ripristina only for database values', async () => {
    install(ADMIN);
    renderApp('/stato/impostazioni');
    expect(await screen.findByRole('heading', { name: 'Contesto' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Caricamenti e OCR' })).toBeInTheDocument();
    expect(await field('Budget di token del contesto')).toHaveValue(12000);
    expect(screen.getByText('predefinito: 8000')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /^Ripristina il predefinito di/ })).toHaveLength(
      1,
    );
    // A key without an Italian label is shown as it is.
    expect(screen.getByText('mystery_knob')).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: /Riconoscimento del testo/ })).toBeChecked();
  });

  it('sends only the changed keys of the group', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    const input = await field('Budget di token del contesto');
    expect(saveContext()).toHaveAttribute('aria-disabled', 'true');
    await user.clear(input);
    await user.type(input, '20000');
    await user.click(screen.getByRole('switch', { name: /Riconoscimento del testo/ }));
    await user.click(saveContext());
    await screen.findByText('Impostazioni salvate.');
    const put = callsTo('PUT', '/settings');
    expect(put).toHaveLength(1);
    expect(put[0]!.body).toEqual({ context_token_budget: 20000 });
    // The other group's draft is still unsaved.
    expect(screen.getByRole('switch', { name: /Riconoscimento del testo/ })).not.toBeChecked();
  });

  it('shows the server validation error under the key, in Italian', async () => {
    install(ADMIN);
    state.putSettings = () =>
      HttpResponse.json(
        {
          detail: [{ loc: ['body', 'context_token_budget'], msg: 'Input should be <= 100000' }],
        },
        { status: 422 },
      );
    const { user } = renderApp('/stato/impostazioni');
    const input = await field('Budget di token del contesto');
    await user.clear(input);
    await user.type(input, '90000');
    await user.click(saveContext());
    expect(
      await screen.findByText('Valore non valido: deve essere tra 1000 e 100000.'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Input should be/)).toBeNull();
    expect(input).toHaveAttribute('aria-invalid', 'true');
  });

  it('checks a number before sending it', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    const input = await field('Budget di token del contesto');
    await user.clear(input);
    await user.click(saveContext());
    expect(await screen.findByText('Inserisci un numero.')).toBeInTheDocument();
    expect(callsTo('PUT', '/settings')).toHaveLength(0);
  });

  it('puts a setting back to its default with DELETE', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    await user.click(
      await screen.findByRole('button', {
        name: 'Ripristina il predefinito di Budget di token del contesto',
      }),
    );
    await screen.findByText('Impostazione ripristinata.');
    expect(callsTo('DELETE', '/settings/context_token_budget')).toHaveLength(1);
    await waitFor(async () =>
      expect(await field('Budget di token del contesto')).toHaveValue(8000),
    );
    expect(screen.queryByRole('button', { name: /^Ripristina il predefinito di/ })).toBeNull();
  });

  it('lists read-only keys as set or not set and never shows a value', async () => {
    install(ADMIN);
    renderApp('/stato/impostazioni');
    const table = await screen.findByRole('table', { name: 'Impostazioni in sola lettura' });
    expect(
      within(within(table).getByRole('row', { name: /MAGI_SECRET_KEY/ })).getByText('impostato'),
    ).toBeInTheDocument();
    expect(
      within(within(table).getByRole('row', { name: /ANTHROPIC_API_KEY/ })).getByText(
        'non impostato',
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Si modifica nel file di ambiente e richiede un riavvio/),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('TOP-SECRET-VALUE');
  });

  it('asks before leaving with unsaved changes', async () => {
    install(ADMIN);
    const { user, router } = renderApp('/stato/impostazioni');
    const input = await field('Budget di token del contesto');
    await user.clear(input);
    await user.type(input, '15000');
    await user.click(screen.getByRole('tab', { name: 'Consumi' }));
    const dialog = await screen.findByRole('dialog', { name: 'Modifiche non salvate' });
    expect(router.state.location.pathname).toBe('/stato/impostazioni');
    await user.click(within(dialog).getByRole('button', { name: 'Resta qui' }));
    expect(router.state.location.pathname).toBe('/stato/impostazioni');
    await user.click(screen.getByRole('tab', { name: 'Consumi' }));
    await user.click(await screen.findByRole('button', { name: 'Esci senza salvare' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/stato/consumi'));
  });

  it('has a context menu on a row: reset only for database values, and copy the key', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    await field('Budget di token del contesto');
    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('group', { name: 'Passaggi trovati nel contesto' }),
    });
    expect(itemLabels(await screen.findByRole('menu'))).toEqual(['Copia la chiave']);
    await user.keyboard('{Escape}');

    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('group', { name: 'Budget di token del contesto' }),
    });
    const menu = await screen.findByRole('menu');
    expect(itemLabels(menu)).toEqual(['Ripristina il predefinito', 'Copia la chiave']);
    await user.click(within(menu).getByRole('menuitem', { name: /Ripristina il predefinito/ }));
    await waitFor(() =>
      expect(callsTo('DELETE', '/settings/context_token_budget')).toHaveLength(1),
    );
  });
});

describe('Modelli: località, prezzi e budget', () => {
  async function openDrawer(user: ReturnType<typeof renderApp>['user'], name: string) {
    await screen.findByRole('heading', { name });
    await user.click(screen.getByRole('button', { name: `Configura ${name}` }));
    return within(await screen.findByRole('dialog'));
  }

  it('shows the locality as a label to a member', async () => {
    install(MEMBER);
    renderApp('/modelli');
    const card = await screen.findByRole('article', { name: 'Locale' });
    expect(within(card).getByText('Località')).toBeInTheDocument();
    expect(within(card).getByText('Locale', { selector: 'dd' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Configura Claude' })).toBeNull();
  });

  it('changes the locality with a Select, for providers.manage', async () => {
    install(ADMIN);
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    const select = drawer.getByRole('combobox', { name: 'Località' });
    expect(select).toHaveTextContent('Esterno');
    expect(drawer.getByText(/La politica TLP usa la località/)).toBeInTheDocument();
    await chooseOption(user, select, 'trusted');
    await screen.findByText('Località aggiornata.');
    expect(callsTo('PATCH', '/providers/claude')[0]!.body).toEqual({ locality: 'trusted' });
  });

  it('saves prices for the provider and keeps those of the others', async () => {
    install(ADMIN);
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    const input = await drawer.findByLabelText(
      'Prezzo in ingresso per milione di token di claude-mini',
    );
    expect(
      drawer.getByLabelText('Prezzo in ingresso per milione di token di claude-test'),
    ).toHaveValue(3);
    await user.type(input, '1.5');
    await user.type(
      drawer.getByLabelText('Prezzo in uscita per milione di token di claude-mini'),
      '7',
    );
    await user.click(drawer.getByRole('button', { name: 'Salva i prezzi' }));
    await screen.findByText('Prezzi salvati.');
    const body = callsTo('PUT', '/usage/prices')[0]!.body as ModelPrice[];
    expect(body).toHaveLength(3);
    expect(body).toEqual(
      expect.arrayContaining([
        { provider_id: 'local', model: 'llama', input_per_million: 0, output_per_million: 0 },
        {
          provider_id: 'claude',
          model: 'claude-test',
          input_per_million: 3,
          output_per_million: 15,
        },
        {
          provider_id: 'claude',
          model: 'claude-mini',
          input_per_million: 1.5,
          output_per_million: 7,
        },
      ]),
    );
  });

  it('refuses a half-filled price row', async () => {
    install(ADMIN);
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    await user.type(
      await drawer.findByLabelText('Prezzo in ingresso per milione di token di claude-mini'),
      '2',
    );
    await user.click(drawer.getByRole('button', { name: 'Salva i prezzi' }));
    expect(await drawer.findByText('Inserisci un prezzo valido (zero o più).')).toBeInTheDocument();
    expect(callsTo('PUT', '/usage/prices')).toHaveLength(0);
  });

  it('edits and removes a price from the row context menu', async () => {
    install(ADMIN);
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    const rowCell = await drawer.findByText('claude-test');
    await user.pointer({ keys: '[MouseRight]', target: rowCell });
    let menu = await screen.findByRole('menu');
    expect(itemLabels(menu)).toEqual(['Modifica', 'Rimuovi']);
    await user.click(within(menu).getByRole('menuitem', { name: /Modifica/ }));
    await waitFor(() =>
      expect(
        drawer.getByLabelText('Prezzo in ingresso per milione di token di claude-test'),
      ).toHaveFocus(),
    );
    await user.pointer({ keys: '[MouseRight]', target: rowCell });
    menu = await screen.findByRole('menu');
    await user.click(within(menu).getByRole('menuitem', { name: /Rimuovi/ }));
    expect(
      drawer.getByLabelText('Prezzo in ingresso per milione di token di claude-test'),
    ).toHaveValue(null);
    await user.click(drawer.getByRole('button', { name: 'Salva i prezzi' }));
    await screen.findByText('Prezzi salvati.');
    const body = callsTo('PUT', '/usage/prices')[0]!.body as ModelPrice[];
    expect(body.find((p) => p.model === 'claude-test')).toBeUndefined();
  });

  it('saves the monthly budget with the warning threshold and the hard stop', async () => {
    install(ADMIN);
    state.budgets = [];
    const { user } = renderApp('/modelli');
    const drawer = await openDrawer(user, 'Claude');
    const limit = await drawer.findByLabelText('Limite mensile');
    await user.click(drawer.getByRole('button', { name: 'Salva il budget' }));
    expect(await drawer.findByText('Inserisci un limite maggiore di zero.')).toBeInTheDocument();
    await user.type(limit, '250');
    const warn = drawer.getByLabelText('Soglia di avviso (%)');
    await user.clear(warn);
    await user.type(warn, '90');
    await user.click(drawer.getByRole('switch', { name: /Blocca le domande/ }));
    await user.click(drawer.getByRole('button', { name: 'Salva il budget' }));
    await screen.findByText('Budget salvato.');
    expect(callsTo('PUT', '/usage/budgets')[0]!.body).toEqual([
      { provider_id: 'claude', monthly_limit: 250, warn_at_percent: 90, hard_stop: true },
    ]);
  });
});

describe('Politica TLP', () => {
  it('is a read-only table for everyone without collections.manage', async () => {
    install(MEMBER);
    renderApp('/risorse/politica-tlp');
    const table = await screen.findByRole('table', { name: 'Politica TLP' });
    const row = (name: RegExp) => within(table).getByRole('row', { name });
    expect(within(row(/TLP:RED/)).getByText('solo locali')).toBeInTheDocument();
    expect(within(row(/TLP:AMBER\+STRICT/)).getByText('locali e fidati')).toBeInTheDocument();
    expect(within(row(/TLP:CLEAR/)).getByText('tutti')).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Salva la politica' })).toBeNull();
  });

  it('is editable with collections.manage and asks before saving', async () => {
    install(ADMIN);
    const { user } = renderApp('/risorse/politica-tlp');
    const red = await screen.findByRole('combobox', { name: 'TLP:RED' });
    expect(red).toHaveTextContent('solo locali');
    const save = screen.getByRole('button', { name: 'Salva la politica' });
    expect(save).toBeDisabled();
    await chooseOption(user, red, 'trusted');
    await user.click(save);
    const dialog = await screen.findByRole('dialog', { name: 'Salvare la politica TLP?' });
    expect(
      within(dialog).getByText(/potrebbero non raggiungere più certi provider/),
    ).toBeInTheDocument();
    expect(callsTo('PUT', '/tlp-policy')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Salva la politica' }));
    await screen.findByText('Politica TLP salvata.');
    expect(callsTo('PUT', '/tlp-policy')[0]!.body).toEqual({ ...POLICY, red: 'trusted' });
  });

  it('is linked from the collections of Risorse', async () => {
    install(MEMBER);
    renderApp('/risorse');
    expect(await screen.findByRole('link', { name: 'Politica TLP' })).toHaveAttribute(
      'href',
      '/risorse/politica-tlp',
    );
  });
});

describe('AT FIELD exclusion reasons', () => {
  it('marks a provider left out by the TLP policy in the document rail', async () => {
    renderResources(`/risorse/documenti/${D_RUNBOOK}`, undefined, () => {
      newState();
      server.use(
        ...governanceHandlers(),
        http.get('/api/v1/providers', () => HttpResponse.json(state.providers)),
      );
    });
    const atField = await screen.findByRole('region', { name: 'AT FIELD' });
    // The runbook is AMBER: trusted or local only, and Claude is external.
    await waitFor(() => expect(within(atField).getByText('escluso · TLP')).toBeInTheDocument());
    expect(within(atField).getAllByText('ammesso').length).toBeGreaterThan(0);
  });

  it('keeps the plain wording when the TLP policy allows the provider', async () => {
    renderResources(`/risorse/documenti/${D_RUNBOOK}`, undefined, () => {
      newState();
      state.policy.amber = 'any';
      server.use(
        ...governanceHandlers(),
        http.get('/api/v1/providers', () => HttpResponse.json(state.providers)),
      );
    });
    const atField = await screen.findByRole('region', { name: 'AT FIELD' });
    await waitFor(() => expect(within(atField).getAllByText('ammesso').length).toBeGreaterThan(0));
    expect(within(atField).queryByText('escluso · TLP')).toBeNull();
  });

  it('tells a TLP exclusion from a collection one in the chat', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession()],
        stream: {
          frames: [
            frame('phase', {
              phase: 'at_field',
              excluded: [
                { id: 'c2', name: 'Incidenti riservati', reason: 'collection' },
                { id: 'tlp:red', name: 'TLP:RED', reason: 'tlp', tlp: 'red', count: 3 },
              ],
            }),
          ],
          hang: true,
        },
      },
    });
    await user.type(await screen.findByLabelText('La tua domanda'), 'Domanda');
    await user.keyboard('{Enter}');
    expect(
      await screen.findByText(/Collezioni escluse per questo provider: Incidenti riservati$/),
    ).toBeInTheDocument();
    expect(
      screen.getByText('TLP:RED · 3 documenti esclusi per classificazione'),
    ).toBeInTheDocument();
  });

  it('writes the reason in the context of an answer', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Risposta' }),
          ],
        },
        contexts: {
          m2: makeContext({
            at_field_excluded: [
              { id: 'c2', name: 'Incidenti riservati', reason: 'collection' },
              { id: 'tlp:red', name: 'TLP:RED', reason: 'tlp', tlp: 'red', count: 3 },
            ],
          }),
        },
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Contesto' }));
    const dialog = await screen.findByRole('dialog', { name: 'Contesto della risposta' });
    expect(await within(dialog).findByText('Incidenti riservati')).toBeInTheDocument();
    expect(
      within(dialog).getByText('TLP:RED · 3 documenti esclusi per classificazione'),
    ).toBeInTheDocument();
  });
});

describe('budget refusal and notification', () => {
  it('explains a 409 budget_exceeded in the composer area and keeps the question', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: { sessions: [makeSession()], stream: null },
    });
    server.use(
      http.post('/api/v1/sessions/s1/messages', () =>
        HttpResponse.json(errorBody('budget_exceeded'), { status: 409 }),
      ),
    );
    await user.type(await screen.findByLabelText('La tua domanda'), 'La mia domanda');
    await user.keyboard('{Enter}');
    expect(
      await screen.findByText('Il budget mensile di questo provider è esaurito.'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('La tua domanda')).toHaveValue('La mia domanda');
  });

  it('writes the budget.warning notification', () => {
    const item = (params: NotificationItem['params']): NotificationItem => ({
      id: 'n',
      kind: 'budget.warning',
      created_at: new Date().toISOString(),
      read_at: null,
      params,
      link: { type: 'provider', id: 'claude' },
    });
    expect(notificationText(item({ provider_name: 'Claude' }))).toBe(
      'Il budget mensile di Claude ha superato la soglia di avviso.',
    );
    expect(notificationText(item({ provider_name: 'Claude', percent: 80 }))).toBe(
      'Il budget mensile di Claude ha raggiunto il 80%.',
    );
  });
});

describe('palette', () => {
  it('offers the new pages to those who may open them', async () => {
    install(ADMIN);
    const { user } = renderApp('/sessioni');
    await screen.findByRole('button', { name: 'Menu utente' });
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByRole('combobox'), 'consumi');
    const labels = (await within(dialog).findAllByRole('option')).map((o) => o.textContent ?? '');
    expect(labels.some((l) => l.startsWith('Consumi'))).toBe(true);
    expect(labels.some((l) => l.startsWith('I miei consumi'))).toBe(true);
  });

  it('does not offer Consumi or Impostazioni to a plain member', async () => {
    install(MEMBER);
    const { user } = renderApp('/sessioni');
    await screen.findByRole('button', { name: 'Menu utente' });
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByRole('combobox'), 'consumi');
    const labels = (await within(dialog).findAllByRole('option')).map((o) => o.textContent ?? '');
    expect(labels.some((l) => l.startsWith('I miei consumi'))).toBe(true);
    expect(labels.some((l) => /^Consumi/.test(l))).toBe(false);
  });
});

describe('wave 13 server shapes', () => {
  it('uses a singular for one excluded document', async () => {
    const { user } = renderSessions('/sessioni/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Risposta' }),
          ],
        },
        contexts: {
          m2: makeContext({
            at_field_excluded: [
              { id: 'tlp:amber', name: 'TLP:AMBER', reason: 'tlp', tlp: 'amber', count: 1 },
            ],
          }),
        },
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Contesto' }));
    const dialog = await screen.findByRole('dialog', { name: 'Contesto della risposta' });
    expect(
      await within(dialog).findByText('TLP:AMBER · 1 documento escluso per classificazione'),
    ).toBeInTheDocument();
  });

  it('prefers the providers of the document over its own computation', async () => {
    renderResources(`/risorse/documenti/${D_RUNBOOK}`, undefined, (backend) => {
      newState();
      // The policy would allow everyone, but the server says Claude is held back.
      state.policy.amber = 'any';
      const doc = backend.state.documents.find((d) => d.id === D_RUNBOOK)!;
      Object.assign(doc, {
        providers: [
          { provider_id: 'claude', tlp_excluded: true },
          { provider_id: 'local', tlp_excluded: false },
        ],
      });
      server.use(
        ...governanceHandlers(),
        http.get('/api/v1/providers', () => HttpResponse.json(state.providers)),
      );
    });
    const atField = await screen.findByRole('region', { name: 'AT FIELD' });
    await waitFor(() => expect(within(atField).getByText('escluso · TLP')).toBeInTheDocument());
    expect(within(atField).getAllByText('ammesso')).toHaveLength(1);
  });

  it('explains a refused locality change in Italian', async () => {
    install(ADMIN);
    server.use(
      http.patch('/api/v1/providers/:id', () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(screen.getByRole('button', { name: 'Configura Claude' }));
    const drawer = within(await screen.findByRole('dialog'));
    await chooseOption(user, drawer.getByRole('combobox', { name: 'Località' }), 'local');
    expect(
      await drawer.findByText(
        'Serve anche il permesso di gestire le collezioni per rendere questo provider più fidato.',
      ),
    ).toBeInTheDocument();
  });

  it('treats the lower bound of the OCR timeout as exclusive', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    const input = await screen.findByRole('spinbutton', {
      name: 'Tempo massimo dell’OCR (secondi)',
    });
    await user.clear(input);
    await user.type(input, '0');
    await user.click(
      screen.getByRole('button', { name: /Salva le modifiche del gruppo Caricamenti/ }),
    );
    expect(
      await screen.findByText('Valore non valido: deve essere maggiore di 0.'),
    ).toBeInTheDocument();
    expect(callsTo('PUT', '/settings')).toHaveLength(0);
  });

  it('wants three capital letters for the currency', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    const input = await screen.findByRole('textbox', { name: 'Valuta dei costi' });
    await user.clear(input);
    await user.type(input, 'eur');
    await user.click(screen.getByRole('button', { name: /Salva le modifiche del gruppo Governo/ }));
    expect(
      await screen.findByText('Usa tre lettere maiuscole, per esempio EUR.'),
    ).toBeInTheDocument();
    await user.clear(input);
    await user.type(input, 'USD');
    await user.click(screen.getByRole('button', { name: /Salva le modifiche del gruppo Governo/ }));
    await screen.findByText('Impostazioni salvate.');
    expect(callsTo('PUT', '/settings')[0]!.body).toEqual({ currency: 'USD' });
  });

  it('refreshes from the PUT answer without asking again, and explains unknown_setting', async () => {
    install(ADMIN);
    const { user } = renderApp('/stato/impostazioni');
    const input = await screen.findByRole('spinbutton', { name: 'Budget di token del contesto' });
    await user.clear(input);
    await user.type(input, '20000');
    await user.click(
      screen.getByRole('button', { name: /Salva le modifiche del gruppo Contesto/ }),
    );
    await screen.findByText('Impostazioni salvate.');
    expect(callsTo('GET', '/settings')).toHaveLength(1);

    state.putSettings = () => HttpResponse.json(errorBody('unknown_setting'), { status: 422 });
    await user.clear(input);
    await user.type(input, '21000');
    await user.click(
      screen.getByRole('button', { name: /Salva le modifiche del gruppo Contesto/ }),
    );
    expect(
      await screen.findByText('Impostazione sconosciuta o non modificabile qui.'),
    ).toBeInTheDocument();
  });

  it('shows the duplicate_entry error of the price list in Italian', async () => {
    install(ADMIN);
    server.use(
      http.put('/api/v1/usage/prices', () =>
        HttpResponse.json(errorBody('duplicate_entry'), { status: 422 }),
      ),
    );
    const { user } = renderApp('/modelli');
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(screen.getByRole('button', { name: 'Configura Claude' }));
    const drawer = within(await screen.findByRole('dialog'));
    await drawer.findByLabelText('Prezzo in ingresso per milione di token di claude-test');
    await user.click(drawer.getByRole('button', { name: 'Salva i prezzi' }));
    expect(
      await drawer.findByText('Un modello compare due volte nella lista.'),
    ).toBeInTheDocument();
  });
});

describe('security review follow-ups', () => {
  it('reads prices, limits and month-to-date as decimal strings', async () => {
    install(ADMIN);
    state.prices = [
      {
        provider_id: 'claude',
        model: 'claude-test',
        input_per_million: '3.0000',
        output_per_million: '15.5000',
      },
    ];
    state.budgets = [
      {
        provider_id: 'claude',
        monthly_limit: '100.00',
        warn_at_percent: 80,
        hard_stop: true,
        month_to_date: '85.50',
      },
    ];
    renderApp('/stato/consumi');
    const table = await screen.findByRole('table', { name: 'Budget del mese in corso' });
    await waitFor(() =>
      expect(within(table).getByText('oltre la soglia di avviso')).toBeInTheDocument(),
    );
    expect(within(table).getByText(/85,50/)).toBeInTheDocument();
  });

  it('shows string prices in the price table and sends numbers back', async () => {
    install(ADMIN);
    state.prices = [
      {
        provider_id: 'claude',
        model: 'claude-test',
        input_per_million: '3.0000',
        output_per_million: '15.5000',
      },
    ];
    const { user } = renderApp('/modelli');
    const drawer = await openProvider(user);
    expect(
      await drawer.findByLabelText('Prezzo in ingresso per milione di token di claude-test'),
    ).toHaveValue(3);
    await user.click(drawer.getByRole('button', { name: 'Salva i prezzi' }));
    await screen.findByText('Prezzi salvati.');
    expect(callsTo('PUT', '/usage/prices')[0]!.body).toEqual([
      {
        provider_id: 'claude',
        model: 'claude-test',
        input_per_million: 3,
        output_per_million: 15.5,
      },
    ]);
  });

  it('writes a user that was deleted as "Utente eliminato"', async () => {
    install(READER);
    state.usage = () =>
      report({
        items: [
          {
            key: 'u0',
            label: 'Deleted user',
            deleted: true,
            answers: 2,
            calls: 2,
            input_tokens: 1,
            output_tokens: 1,
            cost: '0.1',
          },
          {
            key: 'u1',
            label: 'Bruno Verdi',
            deleted: false,
            answers: 1,
            calls: 1,
            input_tokens: 1,
            output_tokens: 1,
            cost: '0.1',
          },
        ],
      });
    const { user } = renderApp('/stato/consumi');
    await screen.findByRole('table', { name: 'Consumi del periodo' });
    await user.click(screen.getByRole('button', { name: 'Utente' }));
    const table = await screen.findByRole('table', { name: 'Consumi del periodo' });
    await waitFor(() => expect(within(table).getByText('Utente eliminato')).toBeInTheDocument());
    expect(within(table).getByText('Bruno Verdi')).toBeInTheDocument();
  });

  it('explains an invalid or too long date range', async () => {
    install(READER);
    server.use(
      http.get('/api/v1/usage', () =>
        HttpResponse.json(errorBody('invalid_date'), { status: 422 }),
      ),
    );
    renderApp('/stato/consumi');
    expect(
      await screen.findByText('Intervallo di date non valido (massimo cinque anni).'),
    ).toBeInTheDocument();
  });

  async function openProvider(user: ReturnType<typeof renderApp>['user']) {
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(screen.getByRole('button', { name: 'Configura Claude' }));
    return within(await screen.findByRole('dialog'));
  }

  it('explains locality_not_local for a provider with a remote address', async () => {
    install(ADMIN);
    server.use(
      http.patch('/api/v1/providers/:id', () =>
        HttpResponse.json(errorBody('locality_not_local'), { status: 422 }),
      ),
    );
    const { user } = renderApp('/modelli');
    const drawer = await openProvider(user);
    await chooseOption(user, drawer.getByRole('combobox', { name: 'Località' }), 'local');
    expect(
      await drawer.findByText(
        'Questo provider non ha un indirizzo locale: può essere solo fidato o esterno.',
      ),
    ).toBeInTheDocument();
  });

  it('says so when a new address moved the locality back to external, and shows the answer', async () => {
    install(ADMIN);
    state.providers[0] = makeProvider({
      id: 'claude',
      display_name: 'Claude',
      locality: 'trusted',
      allows_custom_base_url: true,
      base_url: null,
    });
    server.use(
      http.patch('/api/v1/providers/:id', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        Object.assign(state.providers[0]!, body, { locality: 'external' });
        return HttpResponse.json(state.providers[0]);
      }),
    );
    const { user } = renderApp('/modelli');
    const drawer = await openProvider(user);
    expect(drawer.getByRole('combobox', { name: 'Località' })).toHaveTextContent('Fidato');
    await user.type(drawer.getByLabelText('Indirizzo base'), 'https://example.test/v1');
    await user.click(drawer.getByRole('button', { name: 'Salva l’indirizzo' }));
    expect(
      await screen.findByText(
        'La località è stata riportata a «esterno» perché l’indirizzo è cambiato.',
      ),
    ).toBeInTheDocument();
    expect(drawer.getByRole('combobox', { name: 'Località' })).toHaveTextContent('Esterno');
  });
});
