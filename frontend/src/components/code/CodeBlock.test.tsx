import { act, fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PrintFrame } from '../../features/export/PrintFrame';
import { AnswerMarkdown } from '../../features/sessions/AnswerMarkdown';
import { renderWithProviders } from '../../test/render';
import { Markdown } from '../Markdown';
import { CodeScopeContext } from './staticCode';

const fence = (info: string, code: string) => `\`\`\`${info}\n${code}\n\`\`\``;
const lines = (count: number) =>
  Array.from({ length: count }, (_, i) => `riga ${i + 1}`).join('\n');
const pre = (container: HTMLElement) => container.querySelector('pre')!;

afterEach(() => {
  vi.restoreAllMocks();
  window.getSelection()?.removeAllRanges();
});

describe('code block', () => {
  it('shows the language, highlights, and keeps the text of the document unchanged', () => {
    const { container } = render(<Markdown>{fence('yaml', 'title: a # b')}</Markdown>);
    expect(screen.getByRole('figure', { name: 'Blocco di codice: yaml' })).toBeInTheDocument();
    expect(container.querySelector('[data-token="keyword"]')).toHaveTextContent('title');
    // Comment anchors are offsets into textContent: the header adds nothing to it.
    expect(screen.getByRole('figure').textContent).toBe('title: a # b\n');
  });

  it('says "testo" without a language, also for indented blocks; inline code is untouched', () => {
    const { container } = render(<Markdown>{'    a\n\nvedi `b`'}</Markdown>);
    expect(screen.getByRole('figure', { name: 'Blocco di codice: testo' })).toBeInTheDocument();
    expect(container.querySelector('p code')).toHaveTextContent('b');
    expect(screen.getAllByRole('figure')).toHaveLength(1);
  });

  it('never turns code into markup', () => {
    const { container } = render(
      <Markdown>{fence('html', '<img src=x onerror=alert(1)>')}</Markdown>,
    );
    expect(container.querySelector('img')).toBeNull();
    expect(pre(container)).toHaveTextContent('<img src=x onerror=alert(1)>');
  });

  it('copies the code alone and says so for a moment', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    render(<Markdown>{fence('sql', 'select 1;\nselect 2;')}</Markdown>);
    await user.click(screen.getByRole('button', { name: 'Numeri di riga' }));
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await user.click(screen.getByRole('button', { name: 'Copia' }));
    expect(write).toHaveBeenCalledWith('select 1;\nselect 2;');
    expect(await screen.findByRole('button', { name: 'Copiato' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('Copiato');
    act(() => void vi.advanceTimersByTime(2100));
    expect(screen.getByRole('button', { name: 'Copia' })).toBeInTheDocument();
    vi.useRealTimers();
  });

  it('falls back to the copy command when the clipboard refuses', async () => {
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('no'));
    let copied = '';
    document.execCommand = vi.fn(() => {
      copied = document.querySelector('textarea')!.value;
      return true;
    });
    render(<Markdown>{fence('', 'abc')}</Markdown>);
    await user.click(screen.getByRole('button', { name: 'Copia' }));
    expect(await screen.findByRole('button', { name: 'Copiato' })).toBeInTheDocument();
    expect(copied).toBe('abc');
    expect(document.querySelector('textarea')).toBeNull();
  });

  it.each([
    ['sigma', 'codice.yml'],
    ['yara', 'codice.yar'],
    ['powershell', 'codice.ps1'],
    ['../../x.exe', 'codice.txt'],
  ])('downloads a %s block as %s', async (info, name) => {
    const user = userEvent.setup();
    URL.createObjectURL = vi.fn(() => 'blob:x');
    URL.revokeObjectURL = vi.fn();
    let saved = '';
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved = this.download;
    });
    render(<Markdown>{fence(info, 'x')}</Markdown>);
    await user.click(screen.getByRole('button', { name: 'Scarica' }));
    expect(saved).toBe(name);
  });

  it('wraps and numbers every block, and remembers it', async () => {
    const user = userEvent.setup();
    const source = `${fence('py', 'a')}\n\n${fence('sh', 'b')}`;
    const first = render(<Markdown>{source}</Markdown>);
    await user.click(screen.getAllByRole('button', { name: 'A capo' })[0]!);
    await user.click(screen.getAllByRole('button', { name: 'Numeri di riga' })[0]!);
    for (const block of first.container.querySelectorAll('pre')) {
      expect(block).toHaveAttribute('data-wrap');
      expect(block).toHaveAttribute('data-numbers');
    }
    expect(window.localStorage.getItem('magi.code.wrap')).toBe('1');
    first.unmount();

    const again = render(<Markdown>{source}</Markdown>);
    expect(pre(again.container)).toHaveAttribute('data-numbers');
    for (const button of screen.getAllByRole('button', { name: 'A capo' })) {
      expect(button).toHaveAttribute('aria-pressed', 'true');
    }
  });

  it('keeps 30 lines open', () => {
    render(<Markdown>{fence('', lines(30))}</Markdown>);
    expect(screen.queryByRole('button', { name: /Mostra tutto/ })).toBeNull();
  });

  it('closes a longer block to 16 lines, then opens and closes it', async () => {
    const user = userEvent.setup();
    const { container } = render(<Markdown>{fence('', lines(31))}</Markdown>);
    expect(pre(container)).toHaveAttribute('data-collapsed');
    expect(container.querySelectorAll('[data-extra]')).toHaveLength(15);
    await user.click(screen.getByRole('button', { name: 'Mostra tutto (31 righe)' }));
    expect(pre(container)).not.toHaveAttribute('data-collapsed');
    await user.click(screen.getByRole('button', { name: 'Riduci' }));
    expect(pre(container)).toHaveAttribute('data-collapsed');
  });

  it('offers the same actions in the context menu, by pointer and keyboard', async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    const outer = vi.fn();
    const { container } = render(
      <div onContextMenu={outer}>
        <Markdown>{fence('py', 'x = 1')}</Markdown>
      </div>,
    );
    fireEvent.contextMenu(pre(container));
    const menu = screen.getByRole('menu', { name: 'Azioni sul blocco di codice' });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((item) => item.textContent),
    ).toEqual(['Copia', 'A capo', 'Numeri di riga', 'Scarica']);
    expect(outer).not.toHaveBeenCalled();
    await user.click(within(menu).getByRole('menuitem', { name: 'Copia' }));
    expect(write).toHaveBeenCalledWith('x = 1');

    pre(container).focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    await user.click(screen.getByRole('menuitem', { name: 'A capo' }));
    expect(pre(container)).toHaveAttribute('data-wrap');
    expect(pre(container)).toHaveFocus();
  });

  it('leaves the browser menu when text of the block is selected', () => {
    const { container } = render(<Markdown>{fence('', 'abc def')}</Markdown>);
    window.getSelection()!.selectAllChildren(pre(container));
    expect(fireEvent.contextMenu(pre(container))).toBe(true);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('renders an unclosed fence while streaming, keeping the header state', async () => {
    const user = userEvent.setup();
    const view = render(<AnswerMarkdown>{'Ecco:\n\n```kql\nSecurityEvent'}</AnswerMarkdown>);
    await user.click(screen.getByRole('button', { name: 'A capo' }));
    const button = screen.getByRole('button', { name: 'A capo' });
    view.rerender(<AnswerMarkdown>{'Ecco:\n\n```kql\nSecurityEvent\n| take 1'}</AnswerMarkdown>);
    expect(screen.getByRole('button', { name: 'A capo' })).toBe(button);
    expect(button).toHaveAttribute('aria-pressed', 'true');
    expect(pre(view.container)).toHaveTextContent('| take 1');
  });

  it('keeps citations outside code and markers inside it as written', () => {
    render(
      <AnswerMarkdown citations={[{ label: 'S1', documentId: 'd1', version: 1, title: 'Runbook' }]}>
        {`Prima [S1]\n\n${fence('', 'x[S1]')}\n\nDopo [S1]`}
      </AnswerMarkdown>,
    );
    expect(screen.getAllByRole('button', { name: /Runbook/ })).toHaveLength(2);
    expect(screen.getByRole('figure')).toHaveTextContent('x[S1]');
  });

  it('prints whole, wrapped and without the toolbar', () => {
    const { container } = renderWithProviders(
      <PrintFrame title="t" tlp={null} meta={[]}>
        <Markdown>{fence('py', lines(40))}</Markdown>
      </PrintFrame>,
    );
    expect(pre(container)).toHaveAttribute('data-static');
    expect(container.querySelector('[data-extra]')).toBeNull();
    expect(screen.queryByRole('figure')).toBeNull();
    expect(screen.queryByRole('button', { name: /Copia|Mostra tutto/ })).toBeNull();
    expect(pre(container)).toHaveTextContent('riga 40');
  });
});

describe('a long block of an answer', () => {
  const source = fence('text', lines(60));
  const drawn = (streaming: boolean, expanded: Map<string, boolean>) => (
    <CodeScopeContext.Provider value={{ id: 'm1', streaming, expanded }}>
      <Markdown>{source}</Markdown>
    </CodeScopeContext.Provider>
  );
  const toggle = () => screen.getByRole('button', { name: /Riduci|Mostra tutto/ });

  it('is not closed while streaming, and stays open once saved', () => {
    const expanded = new Map<string, boolean>();
    const live = render(drawn(true, expanded));
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
    live.unmount();
    render(drawn(false, expanded));
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
  });

  it('keeps what the reader chose when drawn again; a saved one starts closed', () => {
    const expanded = new Map<string, boolean>();
    const first = render(drawn(false, expanded));
    expect(toggle()).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle());
    first.unmount();
    render(drawn(false, expanded));
    expect(toggle()).toHaveAttribute('aria-expanded', 'true');
  });
});
