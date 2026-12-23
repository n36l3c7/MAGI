import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { makeMessage, makeSession, makeSource, OTHER_USER } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';

const CITATION = {
  label: 'S1',
  document_id: 'd1',
  version: 3,
  title: 'Runbook ransomware',
  heading_path: '',
};

const backend = (session = makeSession()) => ({
  sessions: [session],
  sources: {
    s1: [makeSource(), makeSource({ document_id: 'd2', title: 'Guida VPN', state: 'pinned' })],
  },
  messages: {
    s1: [
      makeMessage({ id: 'u1', seq: 1, content: 'Come isolo l’host?' }),
      makeMessage({
        id: 'a1',
        seq: 2,
        role: 'assistant',
        content: 'Vedi [S1].',
        model: 'claude-test',
        citations: [CITATION],
      }),
    ],
  },
});

const sharedWithMe = () =>
  makeSession({
    owned: false,
    owner_id: OTHER_USER,
    owner_display_name: 'Bruno Verdi',
    visibility: 'shared',
    my_level: 'read',
  });

/** Labels of the open menu's rows, without the key hints. */
const labels = (menu: HTMLElement) =>
  within(menu)
    .getAllByRole('menuitem')
    .map((i) => i.firstElementChild?.textContent);

const answer = async () => await screen.findByRole('article', { name: 'Risposta' });

describe('context menu on a message', () => {
  it('opens by right click on an answer and shows its context', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    await user.pointer({ keys: '[MouseRight]', target: await answer() });
    const menu = await screen.findByRole('menu', { name: 'Azioni sul messaggio' });
    // Nothing to stop: the answer is complete.
    expect(labels(menu)).toEqual([
      'Copia il testo',
      'Mostra il contesto',
      'Esporta risposta…',
      'Segna come utile',
      'Segna come non utile…',
      'Rigenera',
      'Confronta con…',
    ]);
    await user.click(within(menu).getByRole('menuitem', { name: 'Mostra il contesto' }));
    expect(
      await screen.findByRole('dialog', { name: 'Contesto della risposta' }),
    ).toBeInTheDocument();
  });

  it('opens with Shift+F10 on a question, which offers to copy and to edit the last one', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    const question = (await screen.findByText('Come isolo l’host?')).closest('article')!;
    question.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    const menu = await screen.findByRole('menu', { name: 'Azioni sul messaggio' });
    expect(labels(menu)).toEqual(['Copia il testo', 'Modifica']);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());
    expect(question).toHaveFocus();
  });

  it('copies the text and says so', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    await user.pointer({ keys: '[MouseRight]', target: await answer() });
    await user.click(await screen.findByRole('menuitem', { name: 'Copia il testo' }));
    expect(await screen.findByText('Copiato')).toBeInTheDocument();
  });

  it('offers no stop on a session that is only read', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend(sharedWithMe()) });
    await user.pointer({ keys: '[MouseRight]', target: await answer() });
    const menu = await screen.findByRole('menu');
    expect(labels(menu)).not.toContain('Interrompi');
  });
});

describe('context menu on a source', () => {
  it('on a source card: read, open the document, pin and exclude, and runs pin', async () => {
    const { user, backend: fake } = renderSessions('/sessioni/s1', { backend: backend() });
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: /S1\s*Runbook ransomware/ }),
    });
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla fonte' });
    expect(labels(menu)).toEqual(['Apri la versione 3', 'Apri il documento', 'Fissa', 'Escludi']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Fissa' }));
    await waitFor(() =>
      expect(
        fake.calls.find((c) => c.method === 'PUT' && c.path.endsWith('/sources/d1'))?.body,
      ).toEqual({ state: 'pinned' }),
    );
  });

  it('on a citation chip: opens the cited version in the sources panel', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: 'Fonte S1: Runbook ransomware' }),
    });
    await user.click(await screen.findByRole('menuitem', { name: 'Apri la versione 3' }));
    const panel = await screen.findByRole('dialog', { name: 'Fonti della sessione' });
    expect(
      await within(panel).findByRole('article', { name: 'Documento citato' }),
    ).toBeInTheDocument();
  });

  it('hides pin and exclude for someone who does not own the session', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend(sharedWithMe()) });
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: 'Fonte S1: Runbook ransomware' }),
    });
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla fonte' });
    expect(labels(menu)).toEqual(['Apri la versione 3', 'Apri il documento']);
  });

  it('on a row of the sources panel', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    await user.click(await screen.findByRole('button', { name: 'Fonti' }));
    const panel = await screen.findByRole('dialog', { name: 'Fonti della sessione' });
    const card = (await within(panel).findByRole('heading', { name: 'Guida VPN' })).closest(
      'section',
    )!;
    await user.pointer({ keys: '[MouseRight]', target: card });
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla fonte' });
    // Already pinned: the row offers to unpin. Never cited: nothing to read.
    expect(labels(menu)).toEqual(['Apri il documento', 'Rimuovi fissaggio', 'Escludi']);
  });
});

describe('shortcuts', () => {
  it('f opens the sources, Esc closes the panel', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    await screen.findByRole('article', { name: 'Risposta' });
    await user.keyboard('f');
    expect(await screen.findByRole('dialog', { name: 'Fonti della sessione' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(
        screen.queryByRole('dialog', { name: 'Fonti della sessione' }),
      ).not.toBeInTheDocument(),
    );
  });

  it('c copies the last answer', async () => {
    const { user } = renderSessions('/sessioni/s1', { backend: backend() });
    await screen.findByRole('article', { name: 'Risposta' });
    await user.keyboard('c');
    expect(await screen.findByText('Copiato')).toBeInTheDocument();
  });
});

describe('context menu on a person in the share dialog', () => {
  const withMember = () => ({
    sessions: [makeSession({ visibility: 'shared' })],
    messages: backend().messages,
    members: {
      s1: [
        {
          user_id: OTHER_USER,
          display_name: 'Bruno Verdi',
          deleted: false,
          level: 'read' as const,
          added_at: '2026-12-20T10:00:00Z',
        },
      ],
    },
  });

  it('changes the level and removes the person', async () => {
    const { user, backend: fake } = renderSessions('/sessioni/s1', { backend: withMember() });
    await user.click(await screen.findByRole('button', { name: 'Condividi' }));
    const dialog = await screen.findByRole('dialog', { name: 'Condividi la sessione' });
    const row = (await within(dialog).findByText('Bruno Verdi')).closest('li')!;

    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Azioni sulla persona' });
    expect(labels(menu)).toEqual(['Imposta «Scrittura»', 'Rimuovi']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Imposta «Scrittura»' }));
    await waitFor(() =>
      expect(
        fake.calls.find((c) => c.method === 'PUT' && c.path.endsWith('/members/' + OTHER_USER))
          ?.body,
      ).toEqual({
        level: 'write',
      }),
    );

    row.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Rimuovi' }));
    await waitFor(() => expect(fake.calls.some((c) => c.method === 'DELETE')).toBe(true));
  });
});
