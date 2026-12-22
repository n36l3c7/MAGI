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
      http.get('/api/v1/providers', () => HttpResponse.json([])),
    );
    const { user } = renderApp('/stato/consumi');
    await user.click(await screen.findByRole('button', { name: 'Scopo' }));
    const table = await screen.findByRole('table', { name: 'Consumi del periodo' });
    const row = (await within(table).findByText('Giudizio delle risposte')).closest('tr')!;
    expect(row).toHaveTextContent('7');
    expect(within(table).getByText('Chiamate')).toBeInTheDocument();
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(await screen.findByRole('menuitem', { name: 'Copia i valori' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await chooseOption(user, screen.getByRole('combobox', { name: 'Scopo' }), 'eval_answer');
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
      http.put('/api/v1/settings', async ({ request }) => {
        puts.push(await request.json());
        return HttpResponse.json({ editable, readonly: [] });
      }),
      http.get('/api/v1/providers', () => HttpResponse.json([makeProvider({ id: 'claude' })])),
      http.get('/api/v1/providers/:id/models', () =>
        HttpResponse.json([{ id: 'claude-test', display_name: 'Claude Test', context_window: 1 }]),
      ),
    );
    const { user } = renderApp('/stato/impostazioni');
    const provider = await screen.findByRole('combobox', { name: 'Provider del giudice' });
    expect(provider).toHaveTextContent('Nessun giudice');
    expect(screen.getByText(/legge solo ciò che il suo provider/)).toBeInTheDocument();
    await chooseOption(user, provider, 'claude');
    const save = screen.getByRole('button', {
      name: 'Salva le modifiche del gruppo Valutazione',
    });
    await user.click(save);
    expect(await screen.findByText(/Scegli il modello del giudice, oppure/)).toBeInTheDocument();
    expect(puts).toHaveLength(0);
    const model = screen.getByRole('combobox', { name: 'Modello del giudice' });
    await waitFor(() => expect(model).toBeEnabled());
    await chooseOption(user, model, 'claude-test');
    await user.click(save);
    await waitFor(() =>
      expect(puts).toEqual([{ eval_judge_provider: 'claude', eval_judge_model: 'claude-test' }]),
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
    renderApp('/stato/impostazioni');
    expect(
      await screen.findByText('Riassumi i turni vecchi nelle sessioni lunghe'),
    ).toBeInTheDocument();
    expect(screen.getByText(/i turni vecchi escono dal contesto/)).toBeInTheDocument();
  });
});
