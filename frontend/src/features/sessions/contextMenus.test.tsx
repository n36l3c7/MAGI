import { act, screen, waitFor, within } from '@testing-library/react';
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

const answer = async () => await screen.findByRole('article', { name: 'Answer' });

describe('context menu on a message', () => {
  it('opens by right click on an answer and shows its context', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    await user.pointer({ keys: '[MouseRight]', target: await answer() });
    const menu = await screen.findByRole('menu', { name: 'Message actions' });
    // Nothing to stop: the answer is complete.
    expect(labels(menu)).toEqual([
      'Copy text',
      'Show context',
      'Export answer…',
      'Mark as helpful',
      'Mark as not helpful…',
      'Regenerate',
      'Compare with…',
    ]);
    await user.click(within(menu).getByRole('menuitem', { name: 'Show context' }));
    expect(await screen.findByRole('dialog', { name: 'Answer context' })).toBeInTheDocument();
  });

  it('opens with Shift+F10 on a question, which offers to copy and to edit the last one', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    const question = (await screen.findByText('Come isolo l’host?')).closest('article')!;
    question.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    const menu = await screen.findByRole('menu', { name: 'Message actions' });
    expect(labels(menu)).toEqual(['Copy text', 'Edit']);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument());
    expect(question).toHaveFocus();
  });

  it('copies the text and says so', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    await user.pointer({ keys: '[MouseRight]', target: await answer() });
    await user.click(await screen.findByRole('menuitem', { name: 'Copy text' }));
    expect(await screen.findByText('Copied')).toBeInTheDocument();
  });

  it('offers no stop on a session that is only read', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend(sharedWithMe()) });
    await user.pointer({ keys: '[MouseRight]', target: await answer() });
    const menu = await screen.findByRole('menu');
    expect(labels(menu)).not.toContain('Stop');
  });
});

describe('context menu on a source', () => {
  it('on a source card: read, open the document, pin and exclude, and runs pin', async () => {
    const { user, backend: fake } = renderSessions('/sessions/s1', { backend: backend() });
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: /S1\s*Runbook ransomware/ }),
    });
    const menu = await screen.findByRole('menu', { name: 'Source actions' });
    expect(labels(menu)).toEqual(['Open version 3', 'Open document', 'Pin', 'Exclude']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Pin' }));
    await waitFor(() =>
      expect(
        fake.calls.find((c) => c.method === 'PUT' && c.path.endsWith('/sources/d1'))?.body,
      ).toEqual({ state: 'pinned' }),
    );
  });

  it('on a citation chip: opens the cited version in the sources panel', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: 'Source S1: Runbook ransomware' }),
    });
    await user.click(await screen.findByRole('menuitem', { name: 'Open version 3' }));
    const panel = await screen.findByRole('dialog', { name: 'Session sources' });
    expect(
      await within(panel).findByRole('article', { name: 'Cited document' }),
    ).toBeInTheDocument();
  });

  it('hides pin and exclude for someone who does not own the session', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend(sharedWithMe()) });
    await user.pointer({
      keys: '[MouseRight]',
      target: await screen.findByRole('button', { name: 'Source S1: Runbook ransomware' }),
    });
    const menu = await screen.findByRole('menu', { name: 'Source actions' });
    expect(labels(menu)).toEqual(['Open version 3', 'Open document']);
  });

  it('on a row of the sources panel', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    await user.click(await screen.findByRole('button', { name: 'Sources' }));
    const panel = await screen.findByRole('dialog', { name: 'Session sources' });
    const card = (await within(panel).findByRole('heading', { name: 'Guida VPN' })).closest(
      'section',
    )!;
    await user.pointer({ keys: '[MouseRight]', target: card });
    const menu = await screen.findByRole('menu', { name: 'Source actions' });
    // Already pinned: the row offers to unpin. Never cited: nothing to read.
    expect(labels(menu)).toEqual(['Open document', 'Unpin', 'Exclude']);
  });
});

describe('shortcuts', () => {
  it('f opens the sources, Esc closes the panel', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    await screen.findByRole('article', { name: 'Answer' });
    await user.keyboard('f');
    expect(await screen.findByRole('dialog', { name: 'Session sources' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Session sources' })).not.toBeInTheDocument(),
    );
  });

  it('c copies the last answer', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    await screen.findByRole('article', { name: 'Answer' });
    await user.keyboard('c');
    expect(await screen.findByText('Copied')).toBeInTheDocument();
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
    const { user, backend: fake } = renderSessions('/sessions/s1', { backend: withMember() });
    await user.click(await screen.findByRole('button', { name: 'Share' }));
    const dialog = await screen.findByRole('dialog', { name: 'Share session' });
    const row = (await within(dialog).findByText('Bruno Verdi')).closest('li')!;

    await user.pointer({ keys: '[MouseRight]', target: row });
    const menu = await screen.findByRole('menu', { name: 'Person actions' });
    expect(labels(menu)).toEqual(['Set “Write”', 'Remove']);
    await user.click(within(menu).getByRole('menuitem', { name: 'Set “Write”' }));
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
    await user.click(await screen.findByRole('menuitem', { name: 'Remove' }));
    await waitFor(() => expect(fake.calls.some((c) => c.method === 'DELETE')).toBe(true));
  });
});

describe('context menu on the title of the chat', () => {
  it('carries the buttons of the top bar and the overflow menu', async () => {
    const { user } = renderSessions('/sessions/s1', { backend: backend() });
    const title = await screen.findByRole('heading', { level: 1 });
    await user.pointer({ keys: '[MouseRight]', target: title });
    const menu = await screen.findByRole('menu', { name: 'Session actions' });
    for (const name of ['Share', 'Sources', 'Rename', 'Change model', 'Delete']) {
      expect(labels(menu).some((label) => String(label).startsWith(name))).toBe(true);
    }
    await user.keyboard('{Escape}');
    title.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(await screen.findByRole('menuitem', { name: 'Sources' }));
    expect(await screen.findByRole('dialog', { name: 'Session sources' })).toBeInTheDocument();
  });
});

describe('context menu on the answer being written', () => {
  it('opens on the streamed text too', async () => {
    const { user, backend: fake } = renderSessions('/sessions/s1', { backend: backend() });
    await waitFor(() => expect(fake.eventConnections('s1')).toBeGreaterThan(0));
    act(() => fake.emit('s1', 'answer.started', { message_id: 'a9', asker_id: OTHER_USER }));
    act(() => fake.emit('s1', 'answer.delta', { message_id: 'a9', text: 'Isola l’host' }));
    await user.pointer({
      keys: '[MouseRight]',
      target: await within(screen.getByTestId('live-answer')).findByText('Isola l’host'),
    });
    const menu = await screen.findByRole('menu', { name: 'Message actions' });
    expect(labels(menu)[0]).toBe('Copy text');
  });
});

describe('context menu on a person to add to the share', () => {
  it('offers to add them', async () => {
    const { user } = renderSessions('/sessions/s1', {
      backend: {
        ...backend(),
        candidates: [{ id: OTHER_USER, display_name: 'Bruno Verdi' }],
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Share' }));
    const dialog = await screen.findByRole('dialog', { name: 'Share session' });
    const row = (await within(dialog).findByText('Bruno Verdi')).closest('li')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(labels(await screen.findByRole('menu', { name: 'Person actions' }))).toEqual(['Add']);
  });
});
