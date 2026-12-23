import { act, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Message, Variant } from '../../api/types';
import { chooseOption } from '../../test/select';
import { mockTurnEndpoints, stubUploads } from '../../test/sessions/attachmentsBackend';
import { makeMessage } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

beforeEach(stubUploads);
afterEach(() => vi.unstubAllGlobals());

const variant = (id: string, active: boolean): Variant => ({
  id,
  question_id: 'u1',
  provider: 'claude',
  model: 'claude-test',
  status: 'complete',
  created_at: '2026-12-20T10:00:00Z',
  active,
});

const question = makeMessage({ id: 'u1', content: 'Come isolo l’host?' });
const answer = (id: string, content: string, overrides: Partial<Message> = {}) =>
  makeMessage({
    id,
    seq: 2,
    role: 'assistant',
    content,
    model: 'claude-test',
    input_tokens: 10,
    output_tokens: 20,
    ...overrides,
  });

const two = [variant('a0', false), variant('a1', true)];
const turn = () => [
  question,
  answer('a0', 'Prima risposta', { active: false, variants: two }),
  question,
  answer('a1', 'Seconda risposta', { variants: two }),
];

async function open(
  messages: Message[] = [question, answer('a1', 'Seconda risposta')],
  options: Parameters<typeof mockTurnEndpoints>[1] = {},
) {
  const utils = renderSessions('/sessioni/s1', { backend: { messages: { s1: messages } } });
  mockTurnEndpoints(utils.backend, options);
  await screen.findByText('Seconda risposta');
  return utils;
}

const posted = (backend: { calls: { method: string; path: string; body: unknown }[] }) =>
  backend.calls.filter((c) => c.method === 'POST');

describe('asking the last turn again', () => {
  it('regenerates the answer', async () => {
    const { user, backend } = await open();
    await user.click(await screen.findByRole('button', { name: 'Rigenera' }));
    await waitFor(() =>
      expect(posted(backend)[0]?.path).toBe('/sessions/s1/messages/a1/regenerate'),
    );
  });

  it('edits the question in place; Escape cancels', async () => {
    const { user, backend } = await open();
    await user.click(await screen.findByRole('button', { name: 'Modifica' }));
    const box = screen.getByRole('textbox', { name: 'Modifica la domanda' });
    expect(box).toHaveValue('Come isolo l’host?');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('textbox', { name: 'Modifica la domanda' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Modifica' }));
    const again = screen.getByRole('textbox', { name: 'Modifica la domanda' });
    await user.clear(again);
    await user.type(again, 'E il server?');
    await user.click(screen.getByRole('button', { name: 'Invia modifica' }));
    await waitFor(() => expect(posted(backend)).toHaveLength(1));
    expect(posted(backend)[0]).toMatchObject({
      path: '/sessions/s1/messages/u1/edit',
      body: { content: 'E il server?' },
    });
    await waitFor(() =>
      expect(
        screen.queryByRole('textbox', { name: 'Modifica la domanda' }),
      ).not.toBeInTheDocument(),
    );
  });

  it.each([
    ['not_last_turn', /ultim/i],
    ['stream_in_progress', /risposta/i],
    ['floor_taken', /ha la parola/],
    ['session_archived', /archiviata/i],
  ])('explains %s', async (code, text) => {
    const { user } = await open(undefined, { refuse: { code, status: 409 } });
    await user.click(await screen.findByRole('button', { name: 'Rigenera' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
  });

  it('walks the versions, reads an inactive one and makes it active', async () => {
    const all = turn();
    const { user, backend } = await open([question, all[3]!], { variants: all });
    expect(await screen.findByText('2 / 2')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Risposta precedente' }));
    expect(await screen.findByText('Prima risposta')).toBeInTheDocument();
    expect(screen.queryByText('Seconda risposta')).not.toBeInTheDocument();
    expect(screen.getByText('Versione non attiva: sola lettura.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Rigenera' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Rendi attiva' }));
    await waitFor(() => expect(posted(backend)[0]?.path).toBe('/sessions/s1/messages/a0/activate'));
  });

  it('has the same actions in the context menu of an answer', async () => {
    const all = turn();
    const { user } = await open([question, all[3]!], { variants: all });
    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('article', { name: 'Risposta' }),
    });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul messaggio' });
    for (const name of ['Versione precedente', 'Rigenera', 'Confronta con…']) {
      expect(within(menu).getByRole('menuitem', { name })).toBeInTheDocument();
    }
    await user.click(within(menu).getByRole('menuitem', { name: 'Versione precedente' }));
    expect(await screen.findByText('Prima risposta')).toBeInTheDocument();
  });

  it('refetches the messages when the session changes elsewhere', async () => {
    const { backend } = await open();
    await waitFor(() => expect(backend.eventConnections('s1')).toBe(1));
    backend.messages['s1'] = [question, answer('a1', 'Risposta scelta da un altro')];
    act(() => backend.emit('s1', 'session', { reason: 'settings' }));
    expect(await screen.findByText('Risposta scelta da un altro')).toBeInTheDocument();
  });
});

describe('comparing two models', () => {
  async function compare(width: number) {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(private done: ResizeObserverCallback) {}
        observe() {
          this.done(
            [{ contentRect: { width } } as ResizeObserverEntry],
            this as unknown as ResizeObserver,
          );
        }
        unobserve() {}
        disconnect() {}
      },
    );
    const variants = [variant('a1', true), variant('new', false)];
    const active = answer('a1', 'Seconda risposta', { variants });
    const other = answer('new', 'Risposta del secondo modello', { active: false, variants });
    const utils = await open([question, answer('a1', 'Seconda risposta')], {
      variants: [question, active, question, other],
    });
    await utils.user.click(await screen.findByRole('button', { name: 'Confronta con…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Confronta con un altro modello' });
    await chooseOption(
      utils.user,
      await within(dialog).findByRole('combobox', { name: 'Modello' }),
      'claude-test',
    );
    // The answer is told on the live channel: it has to be connected.
    await waitFor(() => expect(utils.backend.eventConnections('s1')).toBe(1));
    utils.backend.messages['s1'] = [question, active];
    await utils.user.click(within(dialog).getByRole('button', { name: 'Confronta' }));
    await screen.findByText('Risposta del secondo modello');
    return utils;
  }

  it('shows both side by side and keeps the chosen one', async () => {
    const { user, backend } = await compare(900);
    const group = screen.getByRole('group', { name: 'Confronto tra risposte' });
    expect(within(group).getByText('Seconda risposta')).toBeInTheDocument();
    expect(within(group).queryByRole('tablist')).not.toBeInTheDocument();
    expect(within(group).getAllByText('10 in · 20 out')).toHaveLength(2);
    expect(posted(backend)[0]).toMatchObject({
      path: '/sessions/s1/messages/a1/compare',
      body: { provider: 'claude', model: 'claude-test' },
    });
    await user.click(within(group).getAllByRole('button', { name: 'Tieni questa' })[1]!);
    await waitFor(() =>
      expect(posted(backend)[1]?.path).toBe('/sessions/s1/messages/new/activate'),
    );
  });

  it('uses tabs where the column is narrow', async () => {
    await compare(400);
    expect(screen.getByRole('tablist', { name: 'Confronto tra risposte' })).toBeInTheDocument();
  });
});
