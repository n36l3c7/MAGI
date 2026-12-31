import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { makeSession } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { chooseOption } from '../../test/select';
import { makeNotification, mockNotifications } from '../../test/wave12';
import { notificationPath, notificationText, relativeTime } from './labels';

const mixed = () => [
  makeNotification({
    id: 'n1',
    kind: 'session.invited',
    params: { session_title: 'Analisi del phishing', actor_name: 'Bruno Verdi' },
    link: { type: 'session', id: 's1', message_id: 'm2' },
  }),
  makeNotification({ id: 'n2', kind: 'document.changed' }),
  makeNotification({ id: 'n3', kind: 'document.changed', params: {}, link: null }),
  makeNotification({
    id: 'n4',
    kind: 'evaluation.run_finished',
    params: { run_label: 'Giro di prova' },
    link: { type: 'run', id: 'r1' },
    read_at: '2026-12-20T12:00:00Z',
  }),
];

const render = (route = '/sessions') =>
  renderSessions(route, { backend: { sessions: [makeSession({ id: 's1' })] } });

describe('notification texts', () => {
  it('builds an Italian sentence per kind from the parameters', () => {
    const base = makeNotification();
    const text = (kind: string, params: object) =>
      notificationText({ ...base, kind, params, link: null });
    expect(text('session.invited', { session_title: 'S', actor_name: 'Bruno' })).toBe(
      'Bruno added you to the session “S”.',
    );
    expect(text('session.level_changed', { session_title: 'S', level: 'write' })).toContain(
      'in the session “S” is now: write',
    );
    expect(text('document.changed', { document_title: 'D' })).toBe(
      'The document “D” has a new version.',
    );
    expect(text('document.index_failed', { document_title: 'D' })).toContain('failed');
    expect(text('feedback.received', { actor_name: 'Bruno', session_title: 'S' })).toContain(
      'Bruno left feedback',
    );
    expect(text('provider.down', { provider_name: 'Claude' })).toBe('Claude is not reachable.');
    expect(text('evaluation.run_finished', { run_label: 'X' })).toBe('The run “X” has finished.');
    expect(text('document.changed', {})).toBe('This item is no longer available');
    expect(text('qualcosa.di.nuovo', { actor_name: 'Bruno' })).toBe('New notification');
  });

  it('maps a link to a route, and nothing to nothing', () => {
    expect(notificationPath({ type: 'session', id: 's1', message_id: 'm2' })).toBe(
      '/sessions/s1#message-m2',
    );
    expect(notificationPath({ type: 'document', id: 'd1' })).toBe('/resources/documents/d1');
    expect(notificationPath({ type: 'run', id: 'r1' })).toBe('/status/evaluation/runs/r1');
    expect(notificationPath({ type: 'provider', id: 'claude' })).toBe('/models');
    expect(notificationPath(null)).toBeNull();
  });

  it('writes the time relative to now, and the date when it is old', () => {
    const now = Date.parse('2026-12-21T12:00:00Z');
    expect(relativeTime('2026-12-21T11:55:00Z', now)).toBe('5 minutes ago');
    expect(relativeTime('2026-12-21T09:00:00Z', now)).toBe('3 hours ago');
    expect(relativeTime('2026-12-20T12:00:00Z', now)).toBe('yesterday');
    expect(relativeTime('2026-11-01T12:00:00Z', now)).toMatch(/2026/);
  });
});

describe('bell', () => {
  it('shows the unread count in a badge and in its name', async () => {
    mockNotifications(mixed());
    render();
    const bell = await screen.findByRole('button', { name: '3 unread notifications' });
    expect(within(bell).getByText('3')).toBeInTheDocument();
  });

  it('has no badge and a plain name when everything is read', async () => {
    mockNotifications([makeNotification({ read_at: '2026-12-20T12:00:00Z' })]);
    render();
    const bell = await screen.findByRole('button', { name: 'Notifications' });
    expect(within(bell).queryByText('0')).toBeNull();
  });

  it('asks only for the count (unread, limit 1) and again when the window gets the focus', async () => {
    const state = mockNotifications(mixed());
    render();
    await screen.findByRole('button', { name: '3 unread notifications' });
    expect(state.calls[0]!.query).toEqual({ unread: 'true', limit: '1' });
    state.items.push(makeNotification({ id: 'n9' }));
    act(() => {
      window.dispatchEvent(new Event('focus'));
    });
    expect(
      await screen.findByRole('button', { name: '4 unread notifications' }),
    ).toBeInTheDocument();
  });

  it('polls every 60 seconds', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const state = mockNotifications(mixed());
      render();
      await screen.findByRole('button', { name: '3 unread notifications' });
      state.items.push(makeNotification({ id: 'n9' }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(61_000);
      });
      expect(
        await screen.findByRole('button', { name: '4 unread notifications' }),
      ).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('opens a panel with the latest notifications, a sentence each, unread marked in writing', async () => {
    mockNotifications(mixed());
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    expect(
      await within(panel).findByText(
        'Bruno Verdi added you to the session “Analisi del phishing”.',
      ),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText('The document “Runbook ransomware” has a new version.'),
    ).toBeInTheDocument();
    // The neutral line, without a link.
    expect(within(panel).getByText('This item is no longer available')).toBeInTheDocument();
    // Three unread items say so in text; the read one does not.
    expect(within(panel).getAllByText('unread')).toHaveLength(3);
    expect(within(panel).getAllByText('5 minutes ago').length).toBeGreaterThan(0);
  });

  it('asks for the latest 20 when the panel opens', async () => {
    const state = mockNotifications(mixed());
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    await screen.findByRole('dialog', { name: 'Latest notifications' });
    await waitFor(() =>
      expect(state.calls.some((c) => c.query['limit'] === '20' && !c.query['unread'])).toBe(true),
    );
  });

  it('marks an item read and goes to its link when it is clicked', async () => {
    const state = mockNotifications(mixed());
    const { user, router } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    await user.click(
      await within(panel).findByRole('button', { name: /added you to the session/ }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe('/sessions/s1'));
    expect(router.state.location.hash).toBe('#message-m2');
    await waitFor(() =>
      expect(
        state.calls.some((c) => c.method === 'POST' && c.path === '/notifications/n1/read'),
      ).toBe(true),
    );
    expect(
      await screen.findByRole('button', { name: '2 unread notifications' }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Latest notifications' })).toBeNull();
  });

  it('reads a notification without a link in place, without leaving the page', async () => {
    const state = mockNotifications(mixed());
    const { user, router } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    await user.click(
      await within(panel).findByRole('button', { name: /This item is no longer available/ }),
    );
    await waitFor(() =>
      expect(state.calls.some((c) => c.path === '/notifications/n3/read')).toBe(true),
    );
    expect(router.state.location.pathname).toBe('/sessions');
  });

  it('marks everything read', async () => {
    const state = mockNotifications(mixed());
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    await user.click(await within(panel).findByRole('button', { name: 'Mark all as read' }));
    await waitFor(() =>
      expect(state.calls.some((c) => c.path === '/notifications/read-all')).toBe(true),
    );
    expect(await screen.findByRole('button', { name: 'Notifications' })).toBeInTheDocument();
    await waitFor(() => expect(within(panel).queryAllByText('unread')).toHaveLength(0));
  });

  it('closes with Escape and gives the focus back to the bell', async () => {
    mockNotifications(mixed());
    const { user } = render();
    const bell = await screen.findByRole('button', { name: '3 unread notifications' });
    await user.click(bell);
    await screen.findByRole('dialog', { name: 'Latest notifications' });
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Latest notifications' })).toBeNull();
    expect(bell).toHaveFocus();
  });

  it('keeps Tab inside the panel', async () => {
    mockNotifications(mixed());
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    await within(panel).findByText('This item is no longer available');
    for (let i = 0; i < 12; i += 1) {
      await user.tab();
      expect(panel.contains(document.activeElement)).toBe(true);
    }
    for (let i = 0; i < 12; i += 1) {
      await user.tab({ shift: true });
      expect(panel.contains(document.activeElement)).toBe(true);
    }
  });

  it('closes on a click outside', async () => {
    mockNotifications(mixed());
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    await screen.findByRole('dialog', { name: 'Latest notifications' });
    await user.click(await screen.findByRole('heading', { name: 'Sessions', level: 1 }));
    expect(screen.queryByRole('dialog', { name: 'Latest notifications' })).toBeNull();
  });

  it('has a context menu with the same actions as the panel buttons', async () => {
    const state = mockNotifications(mixed());
    const { user } = render();
    const bell = await screen.findByRole('button', { name: '3 unread notifications' });
    await user.pointer({ keys: '[MouseRight]', target: bell });
    expect(screen.getAllByRole('menuitem').map((i) => i.textContent)).toEqual([
      'Notifications',
      'Mark all as read',
      'All notifications',
    ]);
    await user.click(screen.getByRole('menuitem', { name: 'Mark all as read' }));
    await waitFor(() =>
      expect(state.calls.some((c) => c.path === '/notifications/read-all')).toBe(true),
    );
  });

  it('opens the page from the panel', async () => {
    mockNotifications(mixed());
    const { user, router } = render();
    await user.click(await screen.findByRole('button', { name: '3 unread notifications' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    await user.click(await within(panel).findByRole('button', { name: 'All notifications' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/notifications'));
  });

  it('is also there with the sidebar collapsed', async () => {
    mockNotifications(mixed());
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: 'Collapse sidebar' }));
    expect(
      await screen.findByRole('button', { name: '3 unread notifications' }),
    ).toBeInTheDocument();
  });
});

describe('shortcut and palette', () => {
  it('"g n" opens the page', async () => {
    mockNotifications(mixed());
    const { user, router } = render();
    await screen.findByRole('button', { name: '3 unread notifications' });
    await user.keyboard('gn');
    await waitFor(() => expect(router.state.location.pathname).toBe('/notifications'));
  });

  it('has a "Notifiche" item in the palette', async () => {
    mockNotifications(mixed());
    const { user, router } = render();
    await screen.findByRole('button', { name: '3 unread notifications' });
    await user.keyboard('{Control>}k{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' });
    await user.click(await within(palette).findByRole('option', { name: /^Notifications/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/notifications'));
  });
});

describe('notifications page', () => {
  it('lists every notification, newest first as served, with the sentence and the time', async () => {
    mockNotifications(mixed());
    render('/notifications');
    const list = await screen.findByRole('list', { name: 'Notification list' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(4);
    expect(within(list).getByText('The run “Giro di prova” has finished.')).toBeInTheDocument();
  });

  it('asks only for unread ones when the filter says so, and starts again from the first page', async () => {
    const state = mockNotifications(mixed());
    const { user } = render('/notifications');
    await screen.findByRole('list', { name: 'Notification list' });
    await user.click(screen.getByRole('button', { name: /^Filters/ }));
    const popover = await screen.findByRole('dialog', { name: 'Search filters' });
    await chooseOption(user, within(popover).getByRole('combobox', { name: 'Show' }), 'unread');
    await waitFor(() =>
      expect(
        state.calls.some(
          (c) =>
            c.query['unread'] === 'true' && c.query['limit'] === '20' && c.query['offset'] === '0',
        ),
      ).toBe(true),
    );
    const list = await screen.findByRole('list', { name: 'Notification list' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(3));
    expect(screen.getByText('Unread only')).toBeInTheDocument();
  });

  it('pages through 20 at a time', async () => {
    const many = Array.from({ length: 25 }, (_, i) =>
      makeNotification({ id: `p${i}`, params: { document_title: `Doc ${i}` } }),
    );
    const state = mockNotifications(many);
    const { user } = render('/notifications');
    await screen.findByRole('list', { name: 'Notification list' });
    await user.click(screen.getByRole('button', { name: 'Next page' }));
    await waitFor(() => expect(state.calls.some((c) => c.query['offset'] === '20')).toBe(true));
    const list = screen.getByRole('list', { name: 'Notification list' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(5));
  });

  it('has a context menu per item: Apri, Segna come letta, Elimina', async () => {
    const state = mockNotifications(mixed());
    const { user, router } = render('/notifications');
    const list = await screen.findByRole('list', { name: 'Notification list' });
    const row = within(list)
      .getByText('The document “Runbook ransomware” has a new version.')
      .closest('li')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.getAllByRole('menuitem').map((i) => i.firstElementChild?.textContent)).toEqual([
      'Open',
      'Mark as read',
      'Delete',
    ]);
    await user.click(screen.getByRole('menuitem', { name: 'Mark as read' }));
    await waitFor(() =>
      expect(state.calls.some((c) => c.path === '/notifications/n2/read')).toBe(true),
    );
    await user.pointer({ keys: '[MouseRight]', target: row });
    // Read now: the row no longer offers it.
    expect(
      (await screen.findAllByRole('menuitem')).map((i) => i.firstElementChild?.textContent),
    ).toEqual(['Open', 'Delete']);
    await user.click(screen.getByRole('menuitem', { name: 'Delete' }));
    await waitFor(() =>
      expect(state.calls.some((c) => c.method === 'DELETE' && c.path === '/notifications/n2')).toBe(
        true,
      ),
    );
    await waitFor(() =>
      expect(
        within(list).queryByText('The document “Runbook ransomware” has a new version.'),
      ).toBeNull(),
    );
    expect(router.state.location.pathname).toBe('/notifications');
  });

  it('offers no "Apri" on an item that has no link', async () => {
    mockNotifications(mixed());
    const { user } = render('/notifications');
    const list = await screen.findByRole('list', { name: 'Notification list' });
    const row = within(list).getByText('This item is no longer available').closest('li')!;
    await user.pointer({ keys: '[MouseRight]', target: row });
    expect(screen.getAllByRole('menuitem').map((i) => i.firstElementChild?.textContent)).toEqual([
      'Mark as read',
      'Delete',
    ]);
  });

  it("opens an item's link with a click", async () => {
    mockNotifications(mixed());
    const { user, router } = render('/notifications');
    const list = await screen.findByRole('list', { name: 'Notification list' });
    await user.click(within(list).getByRole('button', { name: /Giro di prova/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/status/evaluation/runs/r1'));
  });

  it('shows one real switch per kind, all on by default, and saves the whole map with PATCH', async () => {
    const state = mockNotifications(mixed());
    const { user } = render('/notifications');
    const group = await screen.findByRole('group', { name: 'Events' });
    const switches = within(group).getAllByRole('switch');
    expect(switches).toHaveLength(24);
    // Sessions opened to the whole team are opt-out, like every kind.
    switches.slice(0, 19).forEach((s) => expect(s).toBeChecked());
    expect(switches[18]).toBeChecked();
    const save = screen.getByRole('button', { name: 'Save preferences' });
    expect(save).toBeDisabled();
    // A security notice stays on.
    expect(
      within(group).getByRole('switch', { name: /^Changes to the approval of restores/ }),
    ).toBeDisabled();
    await user.click(within(group).getByRole('switch', { name: 'Unreachable providers' }));
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(state.calls.some((c) => c.method === 'PATCH')).toBe(true));
    const put = state.calls.find((c) => c.method === 'PATCH')!;
    expect(put.path).toBe('/notifications/preferences');
    expect(put.body).toMatchObject({ 'provider.down': false, 'document.changed': true });
    expect(Object.keys(put.body as object)).toHaveLength(24);
    expect(await screen.findByText('Preferences saved.')).toBeInTheDocument();
    expect(save).toBeDisabled();
  });

  it('shows the saved preferences', async () => {
    mockNotifications(mixed()).preferences = { 'provider.down': false };
    render('/notifications');
    const group = await screen.findByRole('group', { name: 'Events' });
    await waitFor(() =>
      expect(
        within(group).getByRole('switch', { name: 'Unreachable providers' }),
      ).not.toBeChecked(),
    );
    expect(within(group).getByRole('switch', { name: 'Session invitations' })).toBeChecked();
  });

  it('searches the sentences of the page', async () => {
    mockNotifications(mixed());
    const { user } = render('/notifications');
    await screen.findByRole('list', { name: 'Notification list' });
    await user.type(screen.getByRole('searchbox', { name: /Search the notifications/ }), 'giro');
    const list = screen.getByRole('list', { name: 'Notification list' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
  });
});

describe('session.owner_changed', () => {
  const item = () =>
    makeNotification({
      kind: 'session.owner_changed',
      params: { session_title: 'Indagine' },
      link: { type: 'session', id: 's1' },
    });
  const SENTENCE =
    'You are now the owner of the session «Indagine»: the account of its owner was deleted.';

  it('has its sentence and leads to the session', () => {
    expect(notificationText(item())).toBe(SENTENCE);
    expect(notificationPath(item().link)).toBe('/sessions/s1');
  });

  it('is listed in the panel with the same context menu as the other kinds', async () => {
    mockNotifications([item()]);
    const { user } = render();
    await user.click(await screen.findByRole('button', { name: '1 unread notification' }));
    const panel = await screen.findByRole('dialog', { name: 'Latest notifications' });
    fireEvent.contextMenu(await within(panel).findByText(SENTENCE));
    expect(screen.getByRole('menu')).toBeInTheDocument();
    expect(screen.getAllByRole('menuitem').length).toBeGreaterThan(0);
  });
});
