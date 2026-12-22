import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { ChatSession, SessionSummary } from '../../api/types';
import { mockAuthServer } from '../../test/authServer';
import { makeMe, READER_PERMISSIONS } from '../../test/fixtures';
import { renderApp } from '../../test/render';
import {
  makeContext,
  makeMessage,
  makeSession,
  mockSessionsBackend,
  type Backend,
} from '../../test/sessions/fakeBackend';

const summary: SessionSummary = {
  id: 'sum1',
  text: 'Si parlava di <i>phishing</i>.',
  turns: 3,
  up_to_message_id: 'a1',
  provider: 'claude',
  model: 'claude-test',
  created_at: '2026-12-22T10:00:00Z',
  sources: [{ document_id: 'd1', version: 2, title: 'Runbook ransomware' }],
};

function open(
  options: {
    session?: Partial<ChatSession>;
    offered?: boolean;
    backend?: Partial<Backend>;
  } = {},
) {
  mockAuthServer({
    ...makeMe({ permissions: READER_PERMISSIONS }),
    suggestions_enabled: options.offered ?? true,
  });
  const backend = mockSessionsBackend({
    sessions: [makeSession(options.session)],
    messages: {
      s1: [
        makeMessage({ id: 'u1', seq: 1 }),
        makeMessage({
          id: 'a1',
          seq: 2,
          role: 'assistant',
          content: 'Risposta.',
          suggestions: ['E poi?', 'Chi avvisare?'],
        }),
      ],
    },
    ...options.backend,
  });
  return { ...renderApp('/sessioni/s1'), backend };
}

const chips = () => screen.queryByRole('list', { name: 'Domande suggerite' });

describe('summary of older turns', () => {
  it('is not shown when there is none', async () => {
    open();
    expect(await screen.findByText('Risposta.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Riassunto dei turni/ })).toBeNull();
  });

  it('folds where the summarized turns end, as plain text with its sources', async () => {
    const { user } = open({ backend: { summaries: { s1: summary } } });
    const toggle = await screen.findByRole('button', {
      name: 'Riassunto dei turni precedenti · 3 turni',
    });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await user.pointer({ keys: '[MouseRight]', target: toggle });
    await user.click(await screen.findByRole('menuitem', { name: 'Mostra il riassunto' }));
    expect(screen.getByText('Si parlava di <i>phishing</i>.')).toBeVisible();
    expect(screen.getByText(/Scritto dal modello claude-test/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Runbook ransomware/ })).toHaveAttribute(
      'href',
      '/risorse/documenti/d1',
    );
  });

  it('appears in the context view with its tokens', async () => {
    const { user } = open({
      backend: {
        contexts: {
          a1: makeContext({
            message_id: 'a1',
            summary,
            composition: {
              instructions: 10,
              pinned: 0,
              retrieved: 0,
              history: 0,
              question: 5,
              summary: 77,
              total: 92,
            },
          }),
        },
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Contesto' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Contesto della risposta' }));
    expect(await dialog.findByText('77')).toBeInTheDocument();
    expect(dialog.getByText('Si parlava di <i>phishing</i>.')).toBeInTheDocument();
  });
});

describe('suggested questions', () => {
  it('put the text in the composer and never send it', async () => {
    const { user, backend } = open();
    await user.click(await screen.findByRole('button', { name: 'E poi?' }));
    expect(screen.getByRole('textbox')).toHaveValue('E poi?');
    await user.pointer({
      keys: '[MouseRight]',
      target: screen.getByRole('button', { name: 'Chi avvisare?' }),
    });
    await user.click(
      await screen.findByRole('menuitem', { name: 'Metti nel campo della domanda' }),
    );
    expect(screen.getByRole('textbox')).toHaveValue('E poi?\nChi avvisare?');
    expect(backend.calls.some((c) => c.method === 'POST' && c.path.endsWith('/messages'))).toBe(
      false,
    );
  });

  it.each([
    ['a read-only participant', { session: { owned: false, my_level: 'read' as const } }],
    ['the session switch off', { session: { suggestions_enabled: false } }],
    ['the instance switch off', { offered: false }],
  ])('are hidden for %s', async (_name, options) => {
    open(options);
    expect(await screen.findByText('Risposta.')).toBeInTheDocument();
    expect(chips()).toBeNull();
  });

  it('arrive on the live channel', async () => {
    const { backend } = open();
    await screen.findByRole('button', { name: 'E poi?' });
    await waitFor(() => expect(backend.eventConnections('s1')).toBe(1));
    backend.emit('s1', 'answer.suggestions', { message_id: 'a1', suggestions: ['Nuova idea?'] });
    expect(await screen.findByRole('button', { name: 'Nuova idea?' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'E poi?' })).toBeNull();
  });

  it('can be switched off for the session from its options', async () => {
    const { user, backend } = open();
    await screen.findByRole('button', { name: 'E poi?' });
    await user.click(screen.getByRole('button', { name: 'Altre azioni' }));
    await user.click(
      await screen.findByRole('menuitem', { name: 'Disattiva le domande suggerite' }),
    );
    await waitFor(() => expect(chips()).toBeNull());
    expect(backend.calls.find((c) => c.method === 'PATCH')?.body).toEqual({
      suggestions_enabled: false,
    });
  });
});
