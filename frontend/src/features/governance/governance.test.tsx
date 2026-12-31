import { listing } from '../../test/listing';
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
    http.patch('/api/v1/settings', async ({ request }) => {
      const body = (await record(request)) as { settings: Record<string, number> };
      if (state.putSettings) return state.putSettings();
      for (const [key, value] of Object.entries(body.settings)) {
        const found = state.settings.editable.find((s) => s.key === key);
        if (found) Object.assign(found, { value, source: 'database' });
      }
      return HttpResponse.json(state.settings);
    }),
    http.post('/api/v1/settings/:key/reset', async ({ request, params }) => {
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
      makeProvider({ id: 'local', display_name: 'Local', kind: 'local', locality: 'local' }),
      makeProvider({ id: 'openai', display_name: 'OpenAI', locality: 'external' }),
    ],
  };
}

function install(permissions: string[]) {
  newState();
  mockAuthServer(makeMe({ permissions }));
  server.use(
    ...governanceHandlers(),
    http.get('/api/v1/providers', () => HttpResponse.json(listing(state.providers))),
    http.get('/api/v1/providers/:id/models', ({ params }) =>
      HttpResponse.json(
        listing(
          params['id'] === 'claude'
            ? [
                { id: 'claude-test', display_name: 'Claude Test', context_window: 1000 },
                { id: 'claude-mini', display_name: 'Claude Mini', context_window: 1000 },
              ]
            : [],
        ),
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
    http.get('/api/v1/collections', () => HttpResponse.json(listing([]))),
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
    const first = renderApp('/status');
    expect(await screen.findByRole('link', { name: 'Console view' })).toBeInTheDocument();
    expect(screen.queryByRole('tablist', { name: 'Status sections' })).toBeNull();
    first.unmount();

    install(READER);
    const second = renderApp('/status');
    expect(tabNames(await screen.findByRole('tablist', { name: 'Status sections' }))).toEqual([
      'Status',
      'Usage',
    ]);
    second.unmount();

    install(['sessions.use', 'settings.manage']);
    const third = renderApp('/status');
    expect(tabNames(await screen.findByRole('tablist', { name: 'Status sections' }))).toEqual([
      'Status',
      'Settings',
      'Tools',
    ]);
    third.unmount();

    install(ADMIN);
    renderApp('/status');
    expect(tabNames(await screen.findByRole('tablist', { name: 'Status sections' }))).toEqual([
      'Status',
      'Usage',
      'Settings',
      'Tools',
    ]);
  });

  it('refuses the routes without the permission', async () => {
    install(MEMBER);
    renderApp('/status/usage');
    expect(
      (await screen.findAllByRole('heading', { name: 'Access not allowed' })).length,
    ).toBeGreaterThan(0);
    expect(callsTo('GET', '/usage')).toHaveLength(0);
  });

  it('moves between the new tabs through the routes', async () => {
    install(ADMIN);
    const { user, router } = renderApp('/status');
    await user.click(await screen.findByRole('tab', { name: 'Usage' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/usage'));
    await user.click(screen.getByRole('tab', { name: 'Settings' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/settings'));
  });
});

describe('Usage', () => {
  it('asks for the current month by day, then regroups and changes the dates', async () => {
    install(READER);
    const { user } = renderApp('/status/usage');
    const month = currentMonth();
    const table = await screen.findByRole('table', { name: 'Usage in the period' });
    expect(callsTo('GET', '/usage')[0]!.query).toEqual({
      from: month.from,
      to: month.to,
      group: 'day',
    });
    expect(within(table).getByText('01/12/2026')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Model' }));
    await waitFor(() => expect(callsTo('GET', '/usage').at(-1)!.query['group']).toBe('model'));
    await user.click(screen.getByRole('button', { name: 'User' }));
    await waitFor(() => expect(callsTo('GET', '/usage').at(-1)!.query['group']).toBe('user'));
    expect(screen.getByRole('button', { name: 'User' })).toHaveAttribute('aria-pressed', 'true');

    const from = screen.getByLabelText('From');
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
    renderApp('/status/usage');
    const totals = await screen.findByRole('list', { name: 'Period totals' });
    expect(within(totals).getByText('5,000')).toBeInTheDocument();
    expect(within(totals).getByText('—')).toBeInTheDocument();
    expect(within(totals).getByText('Price not set for some models')).toBeInTheDocument();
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
    renderApp('/status/usage');
    const totals = await screen.findByRole('list', { name: 'Period totals' });
    expect(within(totals).getByText(/1\.50/)).toBeInTheDocument();
    expect(within(totals).queryByText('Price not set for some models')).toBeNull();
  });

  it('draws one labelled bar per day, for the day grouping only', async () => {
    install(READER);
    const { user } = renderApp('/status/usage');
    const bars = await screen.findByRole('list', { name: 'Tokens per day' });
    expect(within(bars).getByRole('img', { name: '01/12/2026: 1,500 tokens' })).toBeInTheDocument();
    expect(within(bars).getByRole('img', { name: '02/12/2026: 6,000 tokens' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Provider' }));
    await waitFor(() => expect(screen.queryByRole('list', { name: 'Tokens per day' })).toBeNull());
  });

  it('writes the state of each budget in words, from month_to_date', async () => {
    install(READER);
    renderApp('/status/usage');
    const table = await screen.findByRole('table', { name: 'Budgets of the current month' });
    const row = (name: string) => within(table).getByRole('row', { name: new RegExp(name) });
    await waitFor(() =>
      expect(within(row('Claude')).getByText('limit reached')).toBeInTheDocument(),
    );
    expect(within(row('OpenAI')).getByText('over the warning threshold')).toBeInTheDocument();
    expect(within(row('Local')).getByText('within the limit')).toBeInTheDocument();
  });

  it('takes the month-to-date cost from the budgets list, not from a second usage call', async () => {
    install(READER);
    renderApp('/status/usage');
    await screen.findByRole('table', { name: 'Budgets of the current month' });
    expect(callsTo('GET', '/usage')).toHaveLength(1);
    expect(callsTo('GET', '/usage/budgets')).toHaveLength(1);
  });

  it('copies the values of a row from its context menu', async () => {
    install(READER);
    const { user } = renderApp('/status/usage');
    const table = await screen.findByRole('table', { name: 'Usage in the period' });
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
    expect(itemLabels(menu)).toEqual(['Copy values']);
    await user.click(within(menu).getByRole('menuitem', { name: /Copy values/ }));
    await waitFor(() => expect(copied).toContain('01/12/2026'));
    expect(copied).toContain('\t1,000\t');
  });

  it('shows an error with a retry when the report cannot be loaded', async () => {
    install(READER);
    server.use(
      http.get('/api/v1/usage', () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    renderApp('/status/usage');
    expect(await screen.findByText('Could not load the usage.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });
});

describe('own usage', () => {
  it('is reachable from the user menu and asks /usage/me by day and model only', async () => {
    install(MEMBER);
    const { user, router } = renderApp('/sessions');
    await user.click(await screen.findByRole('button', { name: 'User menu' }));
    await user.click(await screen.findByRole('menuitem', { name: 'My usage' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/profile/usage'));
    expect(await screen.findByRole('heading', { name: 'My usage', level: 1 })).toBeInTheDocument();
    await screen.findByRole('table', { name: 'Usage in the period' });
    expect(callsTo('GET', '/usage/me')[0]!.query['group']).toBe('day');
    expect(screen.queryByRole('button', { name: 'User' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Provider' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Model' }));
    await waitFor(() => expect(callsTo('GET', '/usage/me').at(-1)!.query['group']).toBe('model'));
    expect(callsTo('GET', '/usage')).toHaveLength(0);
    expect(screen.queryByRole('heading', { name: 'Monthly budgets' })).toBeNull();
  });
});

describe('Settings', () => {
  const field = (name: string | RegExp) => screen.findByRole('spinbutton', { name });
  const saveContext = () =>
    screen.getByRole('button', { name: 'Save the changes of group Context' });

  it('groups the settings, shows defaults, and offers Ripristina only for database values', async () => {
    install(ADMIN);
    renderApp('/status/settings');
    expect(await screen.findByRole('heading', { name: 'Context' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Uploads and OCR' })).toBeInTheDocument();
    expect(await field('Context token budget')).toHaveValue(12000);
    expect(screen.getByText('default: 8000')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /^Reset .* to default/ })).toHaveLength(1);
    // A key without an Italian label is shown as it is.
    expect(screen.getByText('mystery_knob')).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: /Text recognition/ })).toBeChecked();
  });

  it('sends only the changed keys of the group', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    const input = await field('Context token budget');
    expect(saveContext()).toHaveAttribute('aria-disabled', 'true');
    await user.clear(input);
    await user.type(input, '20000');
    await user.click(screen.getByRole('switch', { name: /Text recognition/ }));
    await user.click(saveContext());
    await screen.findByText('Settings saved.');
    const put = callsTo('PATCH', '/settings');
    expect(put).toHaveLength(1);
    expect(put[0]!.body).toEqual({ settings: { context_token_budget: 20000 } });
    // The other group's draft is still unsaved.
    expect(screen.getByRole('switch', { name: /Text recognition/ })).not.toBeChecked();
  });

  it('shows the server validation error under the key, in Italian', async () => {
    install(ADMIN);
    state.putSettings = () =>
      HttpResponse.json(
        {
          detail: [
            { loc: ['body', 'settings', 'context_token_budget'], msg: 'Input should be <= 100000' },
          ],
        },
        { status: 422 },
      );
    const { user } = renderApp('/status/settings');
    const input = await field('Context token budget');
    await user.clear(input);
    await user.type(input, '90000');
    await user.click(saveContext());
    expect(
      await screen.findByText('Invalid value: it must be between 1000 and 100000.'),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Input should be/)).toBeNull();
    expect(input).toHaveAttribute('aria-invalid', 'true');
  });

  it('checks a number before sending it', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    const input = await field('Context token budget');
    await user.clear(input);
    await user.click(saveContext());
    expect(await screen.findByText('Enter a number.')).toBeInTheDocument();
    expect(callsTo('PATCH', '/settings')).toHaveLength(0);
  });

  it('puts a setting back to its default with a reset', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    await user.click(
      await screen.findByRole('button', {
        name: 'Reset Context token budget to default',
      }),
    );
    await screen.findByText('Setting reset.');
    expect(callsTo('POST', '/settings/context_token_budget/reset')).toHaveLength(1);
    await waitFor(async () => expect(await field('Context token budget')).toHaveValue(8000));
    expect(screen.queryByRole('button', { name: /^Reset .* to default/ })).toBeNull();
  });

  it('lists read-only keys as set or not set and never shows a value', async () => {
    install(ADMIN);
    renderApp('/status/settings');
    const table = await screen.findByRole('table', { name: 'Read-only settings' });
    expect(
      within(within(table).getByRole('row', { name: /MAGI_SECRET_KEY/ })).getByText('set'),
    ).toBeInTheDocument();
    expect(
      within(within(table).getByRole('row', { name: /ANTHROPIC_API_KEY/ })).getByText('not set'),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/edited in the environment file and need a restart/),
    ).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('TOP-SECRET-VALUE');
  });

  it('asks before leaving with unsaved changes', async () => {
    install(ADMIN);
    const { user, router } = renderApp('/status/settings');
    const input = await field('Context token budget');
    await user.clear(input);
    await user.type(input, '15000');
    await user.click(screen.getByRole('tab', { name: 'Usage' }));
    const dialog = await screen.findByRole('dialog', { name: 'Unsaved changes' });
    expect(router.state.location.pathname).toBe('/status/settings');
    await user.click(within(dialog).getByRole('button', { name: 'Stay here' }));
    expect(router.state.location.pathname).toBe('/status/settings');
    await user.click(screen.getByRole('tab', { name: 'Usage' }));
    await user.click(await screen.findByRole('button', { name: 'Leave without saving' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/usage'));
  });

  it('has a context menu on a row: reset only for database values, and copy the key', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    await field('Context token budget');
    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('group', { name: 'Retrieved passages in the context' }),
    });
    expect(itemLabels(await screen.findByRole('menu'))).toEqual(['Copy key']);
    await user.keyboard('{Escape}');

    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('group', { name: 'Context token budget' }),
    });
    const menu = await screen.findByRole('menu');
    expect(itemLabels(menu)).toEqual(['Reset to default', 'Copy key']);
    await user.click(within(menu).getByRole('menuitem', { name: /Reset to default/ }));
    await waitFor(() =>
      expect(callsTo('POST', '/settings/context_token_budget/reset')).toHaveLength(1),
    );
  });
});

describe('Modelli: località, prezzi e budget', () => {
  async function openDrawer(user: ReturnType<typeof renderApp>['user'], name: string) {
    await screen.findByRole('heading', { name });
    await user.click(screen.getByRole('button', { name: `Configure ${name}` }));
    return within(await screen.findByRole('dialog'));
  }

  it('shows the locality as a label to a member', async () => {
    install(MEMBER);
    renderApp('/models');
    const card = await screen.findByRole('article', { name: 'Local' });
    expect(within(card).getByText('Locality')).toBeInTheDocument();
    expect(within(card).getByText('Local', { selector: 'dd' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Configure Claude' })).toBeNull();
  });

  it('changes the locality with a Select, for providers.manage', async () => {
    install(ADMIN);
    const { user } = renderApp('/models');
    const drawer = await openDrawer(user, 'Claude');
    const select = drawer.getByRole('combobox', { name: 'Locality' });
    expect(select).toHaveTextContent('External');
    expect(drawer.getByText(/The TLP policy uses the locality/)).toBeInTheDocument();
    await chooseOption(user, select, 'trusted');
    await screen.findByText('Locality updated.');
    expect(callsTo('PATCH', '/providers/claude')[0]!.body).toEqual({ locality: 'trusted' });
  });

  it('saves prices for the provider and keeps those of the others', async () => {
    install(ADMIN);
    const { user } = renderApp('/models');
    const drawer = await openDrawer(user, 'Claude');
    const input = await drawer.findByLabelText('Input price per million tokens of claude-mini');
    expect(drawer.getByLabelText('Input price per million tokens of claude-test')).toHaveValue(3);
    await user.type(input, '1.5');
    await user.type(drawer.getByLabelText('Output price per million tokens of claude-mini'), '7');
    await user.click(drawer.getByRole('button', { name: 'Save prices' }));
    await screen.findByText('Prices saved.');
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
    const { user } = renderApp('/models');
    const drawer = await openDrawer(user, 'Claude');
    await user.type(
      await drawer.findByLabelText('Input price per million tokens of claude-mini'),
      '2',
    );
    await user.click(drawer.getByRole('button', { name: 'Save prices' }));
    expect(await drawer.findByText('Enter a valid price (zero or more).')).toBeInTheDocument();
    expect(callsTo('PUT', '/usage/prices')).toHaveLength(0);
  });

  it('edits and removes a price from the row context menu', async () => {
    install(ADMIN);
    const { user } = renderApp('/models');
    const drawer = await openDrawer(user, 'Claude');
    const rowCell = await drawer.findByText('claude-test');
    await user.pointer({ keys: '[MouseRight]', target: rowCell });
    let menu = await screen.findByRole('menu');
    expect(itemLabels(menu)).toEqual(['Edit', 'Remove']);
    await user.click(within(menu).getByRole('menuitem', { name: /Edit/ }));
    await waitFor(() =>
      expect(drawer.getByLabelText('Input price per million tokens of claude-test')).toHaveFocus(),
    );
    await user.pointer({ keys: '[MouseRight]', target: rowCell });
    menu = await screen.findByRole('menu');
    await user.click(within(menu).getByRole('menuitem', { name: /Remove/ }));
    expect(drawer.getByLabelText('Input price per million tokens of claude-test')).toHaveValue(
      null,
    );
    await user.click(drawer.getByRole('button', { name: 'Save prices' }));
    await screen.findByText('Prices saved.');
    const body = callsTo('PUT', '/usage/prices')[0]!.body as ModelPrice[];
    expect(body.find((p) => p.model === 'claude-test')).toBeUndefined();
  });

  it('saves the monthly budget with the warning threshold and the hard stop', async () => {
    install(ADMIN);
    state.budgets = [];
    const { user } = renderApp('/models');
    const drawer = await openDrawer(user, 'Claude');
    const limit = await drawer.findByLabelText('Monthly limit');
    await user.click(drawer.getByRole('button', { name: 'Save budget' }));
    expect(await drawer.findByText('Enter a limit greater than zero.')).toBeInTheDocument();
    await user.type(limit, '250');
    const warn = drawer.getByLabelText('Warning threshold (%)');
    await user.clear(warn);
    await user.type(warn, '90');
    await user.click(drawer.getByRole('switch', { name: /Block questions/ }));
    await user.click(drawer.getByRole('button', { name: 'Save budget' }));
    await screen.findByText('Budget saved.');
    expect(callsTo('PUT', '/usage/budgets')[0]!.body).toEqual([
      { provider_id: 'claude', monthly_limit: 250, warn_at_percent: 90, hard_stop: true },
    ]);
  });
});

describe('TLP policy', () => {
  it('is a read-only table for everyone without collections.manage', async () => {
    install(MEMBER);
    renderApp('/resources/tlp-policy');
    const table = await screen.findByRole('table', { name: 'TLP policy' });
    const row = (name: RegExp) => within(table).getByRole('row', { name });
    expect(within(row(/TLP:RED/)).getByText('local only')).toBeInTheDocument();
    expect(within(row(/TLP:AMBER\+STRICT/)).getByText('local and trusted')).toBeInTheDocument();
    expect(within(row(/TLP:CLEAR/)).getByText('all')).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Save policy' })).toBeNull();
  });

  it('is editable with collections.manage and asks before saving', async () => {
    install(ADMIN);
    const { user } = renderApp('/resources/tlp-policy');
    const red = await screen.findByRole('combobox', { name: 'TLP:RED' });
    expect(red).toHaveTextContent('local only');
    const save = screen.getByRole('button', { name: 'Save policy' });
    expect(save).toBeDisabled();
    await chooseOption(user, red, 'trusted');
    await user.click(save);
    const dialog = await screen.findByRole('dialog', { name: 'Save the TLP policy?' });
    expect(within(dialog).getByText(/may no longer reach certain providers/)).toBeInTheDocument();
    expect(callsTo('PUT', '/tlp-policy')).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Save policy' }));
    await screen.findByText('TLP policy saved.');
    expect(callsTo('PUT', '/tlp-policy')[0]!.body).toEqual({ ...POLICY, red: 'trusted' });
  });

  it('is linked from the collections of Risorse', async () => {
    install(MEMBER);
    renderApp('/resources');
    expect(await screen.findByRole('link', { name: 'TLP policy' })).toHaveAttribute(
      'href',
      '/resources/tlp-policy',
    );
  });
});

describe('AT FIELD exclusion reasons', () => {
  it('marks a provider left out by the TLP policy in the document rail', async () => {
    renderResources(`/resources/documents/${D_RUNBOOK}`, undefined, () => {
      newState();
      server.use(
        ...governanceHandlers(),
        http.get('/api/v1/providers', () => HttpResponse.json(listing(state.providers))),
      );
    });
    const atField = await screen.findByRole('region', { name: 'AT FIELD' });
    // The runbook is AMBER: trusted or local only, and Claude is external.
    await waitFor(() => expect(within(atField).getByText('excluded · TLP')).toBeInTheDocument());
    expect(within(atField).getAllByText('allowed').length).toBeGreaterThan(0);
  });

  it('keeps the plain wording when the TLP policy allows the provider', async () => {
    renderResources(`/resources/documents/${D_RUNBOOK}`, undefined, () => {
      newState();
      state.policy.amber = 'any';
      server.use(
        ...governanceHandlers(),
        http.get('/api/v1/providers', () => HttpResponse.json(listing(state.providers))),
      );
    });
    const atField = await screen.findByRole('region', { name: 'AT FIELD' });
    await waitFor(() => expect(within(atField).getAllByText('allowed').length).toBeGreaterThan(0));
    expect(within(atField).queryByText('excluded · TLP')).toBeNull();
  });

  it('tells a TLP exclusion from a collection one in the chat', async () => {
    const { user } = renderSessions('/sessions/s1', {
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
    await user.type(await screen.findByLabelText('Your question'), 'Question');
    await user.keyboard('{Enter}');
    expect(
      await screen.findByText(/Collections excluded for this provider: Incidenti riservati$/),
    ).toBeInTheDocument();
    expect(
      screen.getByText('TLP:RED · 3 documents excluded by classification'),
    ).toBeInTheDocument();
  });

  it('writes the reason in the context of an answer', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Answer' }),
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
    await user.click(await screen.findByRole('button', { name: 'Context' }));
    const dialog = await screen.findByRole('dialog', { name: 'Answer context' });
    expect(await within(dialog).findByText('Incidenti riservati')).toBeInTheDocument();
    expect(
      within(dialog).getByText('TLP:RED · 3 documents excluded by classification'),
    ).toBeInTheDocument();
  });
});

describe('budget refusal and notification', () => {
  it('explains a 409 budget_exceeded in the composer area and keeps the question', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: { sessions: [makeSession()], stream: null },
    });
    server.use(
      http.post('/api/v1/sessions/s1/messages', () =>
        HttpResponse.json(errorBody('budget_exceeded'), { status: 409 }),
      ),
    );
    await user.type(await screen.findByLabelText('Your question'), 'La mia domanda');
    await user.keyboard('{Enter}');
    expect(
      await screen.findByText('The monthly budget of this provider is used up.'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Your question')).toHaveValue('La mia domanda');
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
      'The monthly budget of Claude has passed the warning threshold.',
    );
    expect(notificationText(item({ provider_name: 'Claude', percent: 80 }))).toBe(
      'The monthly budget of Claude has reached 80%.',
    );
  });
});

describe('palette', () => {
  it('offers the new pages to those who may open them', async () => {
    install(ADMIN);
    const { user } = renderApp('/sessions');
    await screen.findByRole('button', { name: 'User menu' });
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByRole('combobox'), 'consumi');
    const labels = (await within(dialog).findAllByRole('option')).map((o) => o.textContent ?? '');
    expect(labels.some((l) => l.startsWith('Usage'))).toBe(true);
    expect(labels.some((l) => l.startsWith('My usage'))).toBe(true);
  });

  it('does not offer Consumi or Impostazioni to a plain member', async () => {
    install(MEMBER);
    const { user } = renderApp('/sessions');
    await screen.findByRole('button', { name: 'User menu' });
    await user.keyboard('{Control>}k{/Control}');
    const dialog = await screen.findByRole('dialog');
    await user.type(within(dialog).getByRole('combobox'), 'consumi');
    const labels = (await within(dialog).findAllByRole('option')).map((o) => o.textContent ?? '');
    expect(labels.some((l) => l.startsWith('My usage'))).toBe(true);
    expect(labels.some((l) => /^Usage/.test(l))).toBe(false);
  });
});

describe('wave 13 server shapes', () => {
  it('uses a singular for one excluded document', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: {
        sessions: [makeSession()],
        messages: {
          s1: [
            makeMessage({ id: 'u1', seq: 1 }),
            makeMessage({ id: 'm2', seq: 2, role: 'assistant', content: 'Answer' }),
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
    await user.click(await screen.findByRole('button', { name: 'Context' }));
    const dialog = await screen.findByRole('dialog', { name: 'Answer context' });
    expect(
      await within(dialog).findByText('TLP:AMBER · 1 document excluded by classification'),
    ).toBeInTheDocument();
  });

  it('prefers the providers of the document over its own computation', async () => {
    renderResources(`/resources/documents/${D_RUNBOOK}`, undefined, (backend) => {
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
        http.get('/api/v1/providers', () => HttpResponse.json(listing(state.providers))),
      );
    });
    const atField = await screen.findByRole('region', { name: 'AT FIELD' });
    await waitFor(() => expect(within(atField).getByText('excluded · TLP')).toBeInTheDocument());
    expect(within(atField).getAllByText('allowed')).toHaveLength(1);
  });

  it('explains a refused locality change in Italian', async () => {
    install(ADMIN);
    server.use(
      http.patch('/api/v1/providers/:id', () =>
        HttpResponse.json(errorBody('permission_denied'), { status: 403 }),
      ),
    );
    const { user } = renderApp('/models');
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(screen.getByRole('button', { name: 'Configure Claude' }));
    const drawer = within(await screen.findByRole('dialog'));
    await chooseOption(user, drawer.getByRole('combobox', { name: 'Locality' }), 'local');
    expect(
      await drawer.findByText(
        'The permission to manage collections is also required to make this provider more trusted.',
      ),
    ).toBeInTheDocument();
  });

  it('treats the lower bound of the OCR timeout as exclusive', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    const input = await screen.findByRole('spinbutton', {
      name: 'Maximum OCR time (seconds)',
    });
    await user.clear(input);
    await user.type(input, '0');
    await user.click(screen.getByRole('button', { name: /Save the changes of group Uploads/ }));
    expect(
      await screen.findByText('Invalid value: it must be greater than 0.'),
    ).toBeInTheDocument();
    expect(callsTo('PATCH', '/settings')).toHaveLength(0);
  });

  it('wants three capital letters for the currency', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    const input = await screen.findByRole('textbox', { name: 'Cost currency' });
    await user.clear(input);
    await user.type(input, 'eur');
    await user.click(screen.getByRole('button', { name: /Save the changes of group Governance/ }));
    expect(
      await screen.findByText('Use three capital letters, for example EUR.'),
    ).toBeInTheDocument();
    await user.clear(input);
    await user.type(input, 'USD');
    await user.click(screen.getByRole('button', { name: /Save the changes of group Governance/ }));
    await screen.findByText('Settings saved.');
    expect(callsTo('PATCH', '/settings')[0]!.body).toEqual({ settings: { currency: 'USD' } });
  });

  it('refreshes from the PUT answer without asking again, and explains unknown_setting', async () => {
    install(ADMIN);
    const { user } = renderApp('/status/settings');
    const input = await screen.findByRole('spinbutton', { name: 'Context token budget' });
    await user.clear(input);
    await user.type(input, '20000');
    await user.click(screen.getByRole('button', { name: /Save the changes of group Context/ }));
    await screen.findByText('Settings saved.');
    expect(callsTo('GET', '/settings')).toHaveLength(1);

    state.putSettings = () => HttpResponse.json(errorBody('unknown_setting'), { status: 422 });
    await user.clear(input);
    await user.type(input, '21000');
    await user.click(screen.getByRole('button', { name: /Save the changes of group Context/ }));
    expect(
      await screen.findByText('Unknown setting, or one that cannot be changed here.'),
    ).toBeInTheDocument();
  });

  it('shows the duplicate_entry error of the price list in Italian', async () => {
    install(ADMIN);
    server.use(
      http.put('/api/v1/usage/prices', () =>
        HttpResponse.json(errorBody('duplicate_entry'), { status: 422 }),
      ),
    );
    const { user } = renderApp('/models');
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(screen.getByRole('button', { name: 'Configure Claude' }));
    const drawer = within(await screen.findByRole('dialog'));
    await drawer.findByLabelText('Input price per million tokens of claude-test');
    await user.click(drawer.getByRole('button', { name: 'Save prices' }));
    expect(await drawer.findByText('A model appears twice in the list.')).toBeInTheDocument();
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
    renderApp('/status/usage');
    const table = await screen.findByRole('table', { name: 'Budgets of the current month' });
    await waitFor(() =>
      expect(within(table).getByText('over the warning threshold')).toBeInTheDocument(),
    );
    expect(within(table).getByText(/85\.50/)).toBeInTheDocument();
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
    const { user } = renderApp('/models');
    const drawer = await openProvider(user);
    expect(
      await drawer.findByLabelText('Input price per million tokens of claude-test'),
    ).toHaveValue(3);
    await user.click(drawer.getByRole('button', { name: 'Save prices' }));
    await screen.findByText('Prices saved.');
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
    const { user } = renderApp('/status/usage');
    await screen.findByRole('table', { name: 'Usage in the period' });
    await user.click(screen.getByRole('button', { name: 'User' }));
    const table = await screen.findByRole('table', { name: 'Usage in the period' });
    await waitFor(() => expect(within(table).getByText('Deleted user')).toBeInTheDocument());
    expect(within(table).getByText('Bruno Verdi')).toBeInTheDocument();
  });

  it('explains an invalid or too long date range', async () => {
    install(READER);
    server.use(
      http.get('/api/v1/usage', () =>
        HttpResponse.json(errorBody('invalid_date'), { status: 422 }),
      ),
    );
    renderApp('/status/usage');
    expect(await screen.findByText('Invalid date range (five years at most).')).toBeInTheDocument();
  });

  async function openProvider(user: ReturnType<typeof renderApp>['user']) {
    await screen.findByRole('heading', { name: 'Claude' });
    await user.click(screen.getByRole('button', { name: 'Configure Claude' }));
    return within(await screen.findByRole('dialog'));
  }

  it('explains locality_not_local for a provider with a remote address', async () => {
    install(ADMIN);
    server.use(
      http.patch('/api/v1/providers/:id', () =>
        HttpResponse.json(errorBody('locality_not_local'), { status: 422 }),
      ),
    );
    const { user } = renderApp('/models');
    const drawer = await openProvider(user);
    await chooseOption(user, drawer.getByRole('combobox', { name: 'Locality' }), 'local');
    expect(
      await drawer.findByText(
        'This provider has no local address: it can only be trusted or external.',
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
    const { user } = renderApp('/models');
    const drawer = await openProvider(user);
    expect(drawer.getByRole('combobox', { name: 'Locality' })).toHaveTextContent('Trusted');
    await user.type(drawer.getByLabelText('Base URL'), 'https://example.test/v1');
    await user.click(drawer.getByRole('button', { name: 'Save address' }));
    expect(
      await screen.findByText(
        'The locality was set back to “external” because the address changed.',
      ),
    ).toBeInTheDocument();
    expect(drawer.getByRole('combobox', { name: 'Locality' })).toHaveTextContent('External');
  });
});
