import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';
import type { NikCall, Step, ToolCall } from '../../api/tools';
import type { Me } from '../../api/types';
import { makeMessage, makeSession, ME, type Backend } from '../../test/sessions/fakeBackend';
import { renderSessions } from '../../test/sessions/render';
import { server } from '../../test/server';
import { toCsv } from './nik/csv';

const TABLE = {
  kind: 'table' as const,
  columns: ['host', 'note'],
  rows: [['WS-1', '<img src=x onerror=alert(1)> **bold** https://evil.test']],
  total: 12,
  shown: 1,
};

function makeNikCall(overrides: Partial<NikCall> = {}): NikCall {
  return {
    call_id: 'n1',
    message_id: 'm2',
    step: 1,
    ordinal: 1,
    time: '2026-12-20T10:00:00Z',
    tool: 'nik__run_command',
    title: 'Run command',
    category: 'query',
    status: 'done',
    withheld: false,
    arguments: { body: { query: 'es-search host=WS-1' } },
    summary: 'HTTP 200',
    decision: null,
    decision_note: null,
    decided_by: null,
    decided_at: null,
    error: null,
    at_field_blocked: false,
    tlp: 'green',
    web_url: null,
    operation: { method: 'POST', path: '/api/playground/query' },
    truncated: false,
    result_view: TABLE,
    ...overrides,
  };
}

const NOTE = makeNikCall({
  call_id: 'n2',
  tool: 'nik__add_note',
  title: 'Add note',
  category: 'action',
  arguments: { incident_id: 'inc-1' },
  decision: 'once',
  decided_by: { id: ME.id, display_name: 'Alice', deleted: false },
  decided_at: '2026-12-20T10:01:00Z',
  result_view: { kind: 'record', fields: [{ name: 'id', value: 'note-7' }] },
});

function serveActivity(items: () => NikCall[]) {
  server.use(
    http.get('/api/v1/sessions/:id/nik-activity', () => {
      const all = items();
      return HttpResponse.json({ items: all, total: all.length, limit: 200, offset: 0 });
    }),
  );
}

const question = makeMessage({ id: 'u1', seq: 1, author_id: ME.id });
const answer = makeMessage({
  id: 'm2',
  seq: 2,
  role: 'assistant',
  content: 'Final answer',
  tool_call_count: 1,
});
const saved: Partial<Backend> = { messages: { s1: [question, answer] } };

// The handlers of a test go on top of those of the sessions backend: after rendering.
async function openPanel(
  items: () => NikCall[],
  options: Partial<Backend> = saved,
  me: Partial<Me> = {},
) {
  const rendered = renderSessions('/sessions/s1', { backend: options, me });
  serveActivity(items);
  await rendered.user.click(await screen.findByRole('button', { name: 'Sources' }));
  return rendered;
}

const openTab = async (user: Awaited<ReturnType<typeof openPanel>>['user']) =>
  user.click(await screen.findByRole('tab', { name: 'Nik' }));

describe('the Nik tab', () => {
  it('is there only when the session has calls to Nik', async () => {
    let asked = 0;
    await openPanel(() => {
      asked += 1;
      return [];
    });
    await screen.findByRole('tab', { name: 'Session collections' });
    await waitFor(() => expect(asked).toBeGreaterThan(0));
    expect(screen.queryByRole('tab', { name: 'Nik' })).not.toBeInTheDocument();
  });

  it('shows what is said beside an answer as plain text', async () => {
    const meta = [
      { name: 'status', value: 'done' },
      { name: 'error', value: '<a href="https://evil.test">**x**</a>' },
    ];
    const view = { ...TABLE, meta };
    const { user } = await openPanel(() => [makeNikCall({ result_view: view })]);
    await openTab(user);

    const pair = await screen.findByText('status: done');
    expect(screen.getByText(`error: ${meta[1]!.value}`)).toBeInTheDocument();
    expect(pair.parentElement!.querySelector('a, strong')).toBeNull();
  });

  it('shows the line of a query unescaped, the other arguments under it', async () => {
    const line = '!sentinelone-sdl-run-query query="name=\'Example\' <b>x</b>"';
    const args = { body: { line, wait: 100 } };
    const { user } = await openPanel(() => [makeNikCall({ arguments: args })]);
    await openTab(user);
    const write = vi.spyOn(navigator.clipboard, 'writeText');

    const shown = await screen.findByLabelText('Command');
    expect(shown.textContent).toBe(line);
    expect(shown.querySelector('b')).toBeNull();
    expect(screen.getByText('wait: 100')).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', { name: 'Copy the command of “Nik · Run command”' }),
    );
    expect(write).toHaveBeenLastCalledWith(line);
    await user.click(
      screen.getByRole('button', { name: 'Copy the arguments of “Nik · Run command”' }),
    );
    expect(write).toHaveBeenLastCalledWith(JSON.stringify(args));
  });

  it('shows flat arguments as names and values, nested ones as JSON', async () => {
    const nested = { body: { ids: ['a'] } };
    const { user } = await openPanel(() => [
      makeNikCall({ arguments: { incident_id: 'inc-1', limit: 5 } }),
      { ...NOTE, arguments: nested },
    ]);
    await openTab(user);

    expect(await screen.findByText('incident_id: inc-1')).toBeInTheDocument();
    expect(screen.getByText('limit: 5')).toBeInTheDocument();
    expect(screen.getByLabelText('Arguments').textContent).toBe(JSON.stringify(nested));
    expect(screen.queryByRole('button', { name: /Copy the command/ })).not.toBeInTheDocument();
  });

  it('shows epoch milliseconds of a time column as UTC and copies the number', async () => {
    const view = {
      ...TABLE,
      columns: ['time', 'last_time', 'createTime', 'count', 'timestamp'],
      rows: [['1798514809000', '1798514809000.5', 'soon', '1798514809000', '1798514809']],
    };
    const { user } = await openPanel(() => [makeNikCall({ result_view: view })]);
    await openTab(user);
    const write = vi.spyOn(navigator.clipboard, 'writeText');

    const cells = within(await screen.findByRole('table')).getAllByRole('cell');
    const utc = `${new Date(1798514809000).toISOString().slice(0, 19).replace('T', ' ')}Z`;
    expect(cells.map((cell) => cell.textContent)).toEqual([
      ...[utc, utc, 'soon', '1798514809000', '1798514809'],
    ]);
    expect(cells[0]).toHaveAttribute('title', '1798514809000');
    expect(cells[3]).not.toHaveAttribute('title');
    await user.click(
      screen.getByRole('button', { name: 'Copy the rows of “Nik · Run command” as CSV' }),
    );
    expect(write).toHaveBeenCalledWith(toCsv(view.columns, view.rows));
  });

  it('is there for a reader of the session of another', async () => {
    await openPanel(() => [makeNikCall()], {
      ...saved,
      sessions: [makeSession({ owned: false, my_level: 'read' })],
    });
    expect(await screen.findByRole('tab', { name: 'Nik' })).toBeInTheDocument();
  });

  it('shows the rows as text, says they were cut and counts by category', async () => {
    const { user } = await openPanel(() => [makeNikCall(), NOTE]);
    await openTab(user);

    const table = await screen.findByRole('table', { name: 'Result of “Nik · Run command”' });
    expect(within(table).getByRole('columnheader', { name: 'host' })).toBeInTheDocument();
    expect(within(table).getByRole('cell', { name: TABLE.rows[0]![1]! })).toBeInTheDocument();
    expect(table.querySelector('img, a, strong')).toBeNull();
    expect(screen.getByText('Showing 1 of 12 rows')).toBeInTheDocument();
    expect(screen.getByText('es-search host=WS-1')).toBeInTheDocument();
    expect(screen.getByText('note-7')).toBeInTheDocument();
    expect(screen.getByText(/Approved once · by Alice/)).toBeInTheDocument();

    const filters = screen.getByRole('group', { name: 'Filter by category' });
    for (const name of [
      'All (2)',
      'Queries (1)',
      'Incidents and alerts (0)',
      'Searches (0)',
      'Actions (1)',
    ]) {
      expect(within(filters).getByRole('button', { name })).toBeInTheDocument();
    }
    await user.click(within(filters).getByRole('button', { name: 'Actions (1)' }));
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.getByRole('article', { name: 'Nik · Add note' })).toBeInTheDocument();
    await user.click(within(filters).getByRole('button', { name: 'Searches (0)' }));
    expect(screen.getByRole('heading', { name: 'Nothing here' })).toBeInTheDocument();
  });

  it('copies the rows as CSV', async () => {
    const { user } = await openPanel(() => [makeNikCall()]);
    await openTab(user);
    const write = vi.spyOn(navigator.clipboard, 'writeText');
    await user.click(
      await screen.findByRole('button', { name: 'Copy the rows of “Nik · Run command” as CSV' }),
    );
    expect(write).toHaveBeenCalledWith(toCsv(TABLE.columns, TABLE.rows));
  });

  it('quotes CSV and lets no cell be a formula', () => {
    expect(
      toCsv(
        ['a', 'b'],
        [
          ['x,"y"\nz', '=1+1'],
          ['-5', '@cmd'],
        ],
      ),
    ).toBe('"a","b"\r\n"x,""y"" z","\'=1+1"\r\n"-5","\'@cmd"');
  });

  it('lets no line break, tab or leading space hide a formula', () => {
    expect(toCsv(['h\n=x'], [['a\n=1+1'], ['a\t\r\n@b'], ['\n=cmd'], ['  =1'], ['\t-2+3']])).toBe(
      '"h =x"\r\n"a =1+1"\r\n"a @b"\r\n"\' =cmd"\r\n"\'  =1"\r\n"\' -2+3"',
    );
  });

  it.each([
    ['javascript:alert(1)'],
    ['https://evil.test/incidents/1'],
    ['https://nik.test.evil.test/incidents/1'],
  ])('renders no link for the address %s', async (web_url) => {
    const { user } = await openPanel(
      () => [makeNikCall({ web_url }), { ...NOTE, web_url: 'https://nik.test/incidents/1' }],
      saved,
      { nik_origin: 'https://nik.test' },
    );
    await openTab(user);
    const bad = await screen.findByRole('article', { name: 'Nik · Run command' });
    expect(within(bad).queryByRole('link')).not.toBeInTheDocument();
    // The control: an address of Nik is a link.
    const good = screen.getByRole('article', { name: 'Nik · Add note' });
    expect(within(good).getByRole('link')).toHaveAttribute('href', 'https://nik.test/incidents/1');
  });

  it('shows the mark of a withheld call and no data', async () => {
    const { user } = await openPanel(() => [
      makeNikCall({
        withheld: true,
        arguments: {},
        summary: '',
        result_view: null,
        tlp: null,
        operation: null,
      }),
    ]);
    await openTab(user);
    const item = await screen.findByRole('article', { name: 'Nik · Run command' });
    expect(item).toHaveTextContent('Content not visible');
    expect(within(item).queryByRole('table')).not.toBeInTheDocument();
    expect(within(item).queryByRole('button')).not.toBeInTheDocument();
    expect(item).not.toHaveTextContent('es-search');
  });

  it('is read again when a tool returns', async () => {
    let items = [makeNikCall()];
    const { user, backend } = await openPanel(() => items);
    await openTab(user);
    await screen.findByRole('article', { name: 'Nik · Run command' });
    await waitFor(() => expect(backend.eventConnections('s1')).toBeGreaterThan(0));

    items = [makeNikCall(), NOTE];
    backend.emit('s1', 'answer.tool_result', { message_id: 'm2' });
    expect(await screen.findByRole('article', { name: 'Nik · Add note' })).toBeInTheDocument();
  });

  it('opens on the call named in the steps of the answer', async () => {
    const call: ToolCall = {
      id: 'n1',
      step: 1,
      ordinal: 1,
      tool: 'nik__run_command',
      title: 'Run command',
      kind: 'read',
      destructive: false,
      status: 'done',
      withheld: false,
      arguments: {},
      arguments_hash: 'a'.repeat(64),
      question: null,
      summary: 'HTTP 200',
      result: 'text',
      result_view: TABLE,
      truncated: false,
      error: null,
      tlp: 'green',
      at_field_blocked: false,
      documents: [],
      decision: null,
      decision_note: null,
      decided_by: null,
      requested_at: '2026-12-20T10:00:00Z',
      expires_at: null,
      decided_at: null,
      started_at: null,
      completed_at: null,
    };
    const step: Step = {
      step: 1,
      status: 'complete',
      text: '',
      closing: false,
      input_tokens: null,
      output_tokens: null,
      reasoning_tokens: null,
      started_at: '2026-12-20T10:00:00Z',
      completed_at: null,
      calls: [call],
    };
    const { user } = renderSessions('/sessions/s1', { backend: saved });
    server.use(
      http.get('/api/v1/sessions/:id/messages/:message/steps', () =>
        HttpResponse.json({
          message_id: 'm2',
          status: 'complete',
          withheld: false,
          tools: 'available',
          limit_reached: null,
          steps: [step],
        }),
      ),
    );
    serveActivity(() => [makeNikCall()]);
    await user.click(await screen.findByRole('button', { name: /Steps/ }));
    const made = await screen.findByRole('article', { name: 'Nik · Run command' });
    expect(made).toHaveTextContent('12 rows');
    expect(within(made).queryByRole('table')).not.toBeInTheDocument();

    await user.click(
      within(made).getByRole('button', {
        name: 'Open the rows of “Nik · Run command” in the Nik tab',
      }),
    );
    expect(await screen.findByRole('tab', { name: 'Nik' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    const table = await screen.findByRole('table');
    await waitFor(() => expect(table.closest('article')).toHaveFocus());
  });
});

const WIDE = {
  kind: 'table' as const,
  columns: ['host', 'count', 'note'],
  rows: [
    ['WS-10', '9', 'beta'],
    ['WS-2', '100', `<b>alpha</b> ${'long '.repeat(60)}`],
    ['WS-1', '20', 'beta'],
  ],
  total: 3,
  shown: 3,
};

describe('the full size of a result', () => {
  async function openFull() {
    const rendered = await openPanel(() => [
      makeNikCall({ arguments: { body: { line: '!run query' } }, result_view: WIDE }),
    ]);
    await openTab(rendered.user);
    const opener = await screen.findByRole('button', {
      name: 'Open the result of “Nik · Run command” full size',
    });
    await rendered.user.click(opener);
    const dialog = await screen.findByRole('dialog', { name: 'Nik · Run command' });
    const hosts = () =>
      within(dialog)
        .getAllByRole('row')
        .slice(1)
        .map((row) => within(row).getAllByRole('cell')[0]!.textContent);
    return { ...rendered, opener, dialog, hosts };
  }

  it('shows markup literally and opens a long cell', async () => {
    const { user, dialog } = await openFull();
    const cell = within(dialog).getByRole('button', { name: /<b>alpha<\/b>/ });
    expect(dialog.querySelector('b')).toBeNull();
    expect(cell).toHaveAttribute('title', WIDE.rows[1]![2]);
    expect(cell).toHaveAttribute('aria-expanded', 'false');
    cell.focus();
    await user.keyboard('{Enter}');
    expect(cell).toHaveAttribute('aria-expanded', 'true');
  });

  it('wraps the command or not', async () => {
    const { user, dialog } = await openFull();
    const command = within(dialog).getByLabelText('Command');
    await user.click(within(dialog).getByRole('button', { name: 'No wrap' }));
    expect(command).toHaveClass('noWrap');
    await user.click(within(dialog).getByRole('button', { name: 'Wrap' }));
    expect(command).not.toHaveClass('noWrap');
  });

  it('filters, sorts, hides columns and copies what is shown', async () => {
    const { user, dialog, hosts } = await openFull();
    const sort = within(dialog).getByRole('button', { name: 'count' });
    await user.click(sort);
    expect(hosts()).toEqual(['WS-10', 'WS-1', 'WS-2']);
    await user.click(sort);
    expect(hosts()).toEqual(['WS-2', 'WS-1', 'WS-10']);
    await user.click(sort);
    expect(hosts()).toEqual(['WS-10', 'WS-2', 'WS-1']);
    await user.click(within(dialog).getByRole('button', { name: 'host' }));
    expect(hosts()).toEqual(['WS-1', 'WS-2', 'WS-10']);

    await user.type(within(dialog).getByRole('searchbox', { name: 'Filter rows' }), 'BETA');
    expect(hosts()).toEqual(['WS-1', 'WS-10']);
    expect(within(dialog).getByRole('status')).toHaveTextContent('2 of 3 rows');

    await user.click(within(dialog).getByRole('button', { name: 'Columns' }));
    await user.click(within(dialog).getByRole('checkbox', { name: 'count' }));
    expect(within(dialog).queryByRole('columnheader', { name: 'count' })).not.toBeInTheDocument();

    const write = vi.spyOn(navigator.clipboard, 'writeText');
    await user.click(within(dialog).getByRole('button', { name: 'Copy as CSV' }));
    expect(write).toHaveBeenLastCalledWith(
      toCsv(
        ['host', 'note'],
        [
          ['WS-1', 'beta'],
          ['WS-10', 'beta'],
        ],
      ),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Copy command' }));
    expect(write).toHaveBeenLastCalledWith('!run query');
  });

  it('keeps Tab inside, closes on Escape alone and returns to the opener', async () => {
    const { user, dialog, opener } = await openFull();
    expect(within(dialog).getByRole('searchbox')).toHaveFocus();
    await user.tab();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Nik · Run command' })).not.toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Nik' })).toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it('has a context menu on a long cell and copies the command from a column', async () => {
    const { user, dialog } = await openFull();
    const names = () => screen.getAllByRole('menuitem').map((i) => i.textContent);
    const cell = within(dialog).getByRole('button', { name: /<b>alpha<\/b>/ });
    await user.pointer({ keys: '[MouseRight]', target: cell });
    expect(names()).toEqual(['Expand value']);
    await user.click(screen.getByRole('menuitem', { name: 'Expand value' }));
    expect(cell).toHaveAttribute('aria-expanded', 'true');
    await user.pointer({
      keys: '[MouseRight]',
      target: within(dialog).getByRole('columnheader', { name: 'host' }),
    });
    expect(names()).toContain('Copy command');
  });
});
