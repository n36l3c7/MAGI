import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';
import type { ProviderModel } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { errorBody, makeMe, makeProvider } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import { chooseOption } from '../../test/select';
import { server } from '../../test/server';

const MEMBER = ['sessions.use'];
const MANAGER = [...MEMBER, 'providers.manage'];

const models: ProviderModel[] = [
  {
    id: 'claude-a',
    display_name: 'Claude A',
    context_window: null,
    vision: true,
    reasoning: null,
    manual: false,
    vision_override: null,
    reasoning_override: null,
  },
  {
    id: 'claude-manual',
    display_name: 'claude-manual',
    context_window: null,
    vision: null,
    reasoning: true,
    manual: true,
    vision_override: null,
    reasoning_override: true,
  },
];

interface Call {
  method: string;
  path: string;
  body: unknown;
}

function open(permissions: string[], failure?: { status: number; code: string }) {
  const calls: Call[] = [];
  mockAuthServer(makeMe({ permissions }));
  const record = async (request: Request) => {
    const text = await request.text();
    calls.push({
      method: request.method,
      path: new URL(request.url).pathname.replace('/api/v1', ''),
      body: text ? (JSON.parse(text) as unknown) : null,
    });
  };
  const answer = async (request: Request, status: number) => {
    await record(request);
    if (failure) {
      return HttpResponse.json(errorBody(failure.code), { status: failure.status });
    }
    return status === 204
      ? new HttpResponse(null, { status })
      : HttpResponse.json(models[0], { status });
  };
  server.use(
    http.get('/api/v1/providers', () => HttpResponse.json([makeProvider()])),
    http.get('/api/v1/usage/prices', () => HttpResponse.json({ items: [], currency: 'EUR' })),
    http.get('/api/v1/usage/budgets', () => HttpResponse.json({ items: [], currency: 'EUR' })),
    http.get('/api/v1/collections', () => HttpResponse.json([])),
    http.get('/api/v1/providers/:id/models', () => HttpResponse.json(models)),
    http.post('/api/v1/providers/:id/models', ({ request }) => answer(request, 201)),
    http.patch('/api/v1/providers/:id/models/:model', ({ request }) => answer(request, 200)),
    http.delete('/api/v1/providers/:id/models/:model', ({ request }) => answer(request, 204)),
  );
  return { ...renderApp('/modelli'), calls };
}

async function showModels(user: ReturnType<typeof open>['user']) {
  await user.click(await screen.findByRole('button', { name: 'Mostra i modelli' }));
  return within(await screen.findByRole('list', { name: 'Modelli di Claude' }));
}

describe('manual models', () => {
  it('marks them and hides every change without providers.manage', async () => {
    const { user } = open(MEMBER);
    const list = await showModels(user);
    expect(list.getByText('manuale')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Aggiungi modello manuale' })).toBeNull();
    expect(list.queryByRole('button')).toBeNull();
    await user.pointer({
      keys: '[MouseRight]',
      target: list.getByText('claude-manual').closest('li')!,
    });
    expect(screen.getAllByRole('menuitem')).toHaveLength(1);
  });

  it('adds a model with its capabilities', async () => {
    const { user, calls } = open(MANAGER);
    await showModels(user);
    await user.click(screen.getByRole('button', { name: 'Aggiungi modello manuale' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Aggiungi modello manuale' }));
    await user.type(dialog.getByRole('textbox', { name: 'ID del modello' }), 'claude-new');
    await chooseOption(user, dialog.getByRole('combobox', { name: /Legge le immagini/ }), 'Sì');
    await user.click(dialog.getByRole('button', { name: 'Prova e aggiungi' }));
    await waitFor(() =>
      expect(calls).toEqual([
        {
          method: 'POST',
          path: '/providers/claude/models',
          body: { model_id: 'claude-new', vision: true },
        },
      ]),
    );
  });

  it.each([
    ['invalid_model', 422, /non è accettabile/],
    ['model_check_failed', 422, /non ha risposto alla prova/],
    ['model_exists', 409, /già nell’elenco/],
    ['budget_exceeded', 409, /budget mensile del provider è esaurito/],
    ['provider_unavailable', 502, /non è raggiungibile/],
  ])('says %s and keeps the dialog', async (code, status, text) => {
    const { user } = open(MANAGER, { code, status });
    await showModels(user);
    await user.click(screen.getByRole('button', { name: 'Aggiungi modello manuale' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Aggiungi modello manuale' }));
    await user.type(dialog.getByRole('textbox', { name: 'ID del modello' }), 'x');
    await user.click(dialog.getByRole('button', { name: 'Prova e aggiungi' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent(text);
  });

  it('clears an override with null from the row menu', async () => {
    const { user, calls } = open(MANAGER);
    const list = await showModels(user);
    await user.click(list.getByRole('button', { name: 'Azioni sul modello claude-manual' }));
    await user.click(screen.getByRole('menuitem', { name: 'Modifica' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Modifica modello' }));
    await chooseOption(
      user,
      dialog.getByRole('combobox', { name: 'Ragionamento esteso' }),
      'Automatico',
    );
    await user.click(dialog.getByRole('button', { name: 'Salva' }));
    await waitFor(() =>
      expect(calls).toEqual([
        {
          method: 'PATCH',
          path: '/providers/claude/models/claude-manual',
          body: { reasoning: null },
        },
      ]),
    );
  });

  it('deletes a manual model from the context menu, and only a manual one', async () => {
    const { user, calls } = open(MANAGER);
    const list = await showModels(user);
    await user.pointer({
      keys: '[MouseRight]',
      target: list.getByText('claude-a').closest('li')!,
    });
    expect(screen.queryByRole('menuitem', { name: 'Elimina' })).toBeNull();
    await user.keyboard('{Escape}');
    await user.pointer({
      keys: '[MouseRight]',
      target: list.getByText('claude-manual').closest('li')!,
    });
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Eliminare il modello?' }));
    await user.click(dialog.getByRole('button', { name: 'Elimina' }));
    await waitFor(() => expect(calls[0]?.method).toBe('DELETE'));
  });

  it('says that a model to delete is already gone', async () => {
    const { user } = open(MANAGER, { code: 'model_not_found', status: 404 });
    const list = await showModels(user);
    await user.click(list.getByRole('button', { name: 'Azioni sul modello claude-manual' }));
    await user.click(screen.getByRole('menuitem', { name: 'Elimina' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Eliminare il modello?' }));
    await user.click(dialog.getByRole('button', { name: 'Elimina' }));
    expect(await dialog.findByRole('alert')).toHaveTextContent('Il modello non esiste più.');
  });
});
