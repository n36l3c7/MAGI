import { listing } from '../../test/listing';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { EditableSetting } from '../../api/governance';
import { mockAuthServer } from '../../test/authServer';
import { makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';

const judge = (key: string): EditableSetting => ({
  key,
  group: 'evaluation',
  type: 'string',
  value: '',
  default: '',
  min: null,
  max: null,
  source: 'environment',
});

describe('usage by purpose', () => {
  it('groups and filters by purpose with Italian names and counts the calls', async () => {
    const queries: URLSearchParams[] = [];
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'usage.read'] }));
    server.use(
      http.get('/api/v1/usage', ({ request }) => {
        const query = new URL(request.url).searchParams;
        queries.push(query);
        const row = {
          answers: 0,
          calls: 7,
          input_tokens: 1,
          output_tokens: 1,
          cost: null,
        };
        return HttpResponse.json({
          items: query.get('group') === 'purpose' ? [{ key: 'judge', label: 'judge', ...row }] : [],
          totals: row,
          currency: 'EUR',
        });
      }),
      http.get('/api/v1/usage/budgets', () => HttpResponse.json({ items: [], currency: 'EUR' })),
      http.get('/api/v1/providers', () => HttpResponse.json(listing([]))),
    );
    const { user } = renderApp('/status/usage');
    await user.click(await screen.findByRole('button', { name: 'Purpose' }));
    const table = await screen.findByRole('table', { name: 'Usage in the period' });
    const row = (await within(table).findByText('Answer judging')).closest('tr')!;
    expect(row).toHaveTextContent('7');
    expect(within(table).getByText('Calls')).toBeInTheDocument();
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(await screen.findByRole('menuitem', { name: 'Copy values' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await chooseOption(user, screen.getByRole('combobox', { name: 'Purpose' }), 'eval_answer');
    await waitFor(() => expect(queries.at(-1)!.get('purpose')).toBe('eval_answer'));
  });
});

describe('judge settings', () => {
  it('are chosen among providers and their models, with an explicit "no judge"', async () => {
    const puts: unknown[] = [];
    const editable = [judge('eval_judge_provider'), judge('eval_judge_model')];
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'settings.manage'] }));
    server.use(
      http.get('/api/v1/settings', () => HttpResponse.json({ editable, readonly: [] })),
      http.patch('/api/v1/settings', async ({ request }) => {
        puts.push(await request.json());
        return HttpResponse.json({ editable, readonly: [] });
      }),
      http.get('/api/v1/providers', () =>
        HttpResponse.json(listing([makeProvider({ id: 'claude' })])),
      ),
      http.get('/api/v1/providers/:id/models', () =>
        HttpResponse.json(
          listing([{ id: 'claude-test', display_name: 'Claude Test', context_window: 1 }]),
        ),
      ),
    );
    const { user } = renderApp('/status/settings');
    const provider = await screen.findByRole('combobox', { name: 'Judge provider' });
    expect(provider).toHaveTextContent('No judge');
    expect(screen.getByText(/reads only what its provider/)).toBeInTheDocument();
    await chooseOption(user, provider, 'claude');
    const save = screen.getByRole('button', {
      name: 'Save the changes of group Evaluation',
    });
    await user.click(save);
    expect(await screen.findByText(/Choose the judge model, or/)).toBeInTheDocument();
    expect(puts).toHaveLength(0);
    const model = screen.getByRole('combobox', { name: 'Judge model' });
    await waitFor(() => expect(model).toBeEnabled());
    await chooseOption(user, model, 'claude-test');
    await user.click(save);
    await waitFor(() =>
      expect(puts).toEqual([
        { settings: { eval_judge_provider: 'claude', eval_judge_model: 'claude-test' } },
      ]),
    );
  });
});

describe('history summary setting', () => {
  it('has an Italian label and says what each position does', async () => {
    const editable: EditableSetting[] = [
      {
        key: 'history_summary_enabled',
        group: 'chat',
        type: 'bool',
        value: true,
        default: true,
        min: null,
        max: null,
        source: 'environment',
      },
    ];
    mockAuthServer(makeMe({ permissions: ['sessions.use', 'settings.manage'] }));
    server.use(http.get('/api/v1/settings', () => HttpResponse.json({ editable, readonly: [] })));
    renderApp('/status/settings');
    expect(await screen.findByText('Summarise old turns in long sessions')).toBeInTheDocument();
    expect(screen.getByText(/old turns drop out of the context/)).toBeInTheDocument();
  });
});
