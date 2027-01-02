import { fireEvent, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  ContextMenu,
  Dialog,
  Select,
  ShortcutsProvider,
  useContextMenu,
  useShortcut,
  type MenuItem,
} from '.';

interface Row {
  id: string;
  name: string;
}

describe('ContextMenu', () => {
  function Host({ onOpen = () => undefined }: { onOpen?: (row: Row) => void }) {
    const menu = useContextMenu<Row>();
    const rows: Row[] = [
      { id: '1', name: 'Uno' },
      { id: '2', name: 'Due' },
    ];
    const items = (row: Row): MenuItem[] => [
      { id: 'open', label: `Apri ${row.name}`, shortcut: 'Invio', onSelect: () => onOpen(row) },
      { id: 'busy', label: 'Esporta', disabled: true, onSelect: () => undefined },
      { id: 'del', label: 'Elimina', danger: true, separated: true, onSelect: () => undefined },
    ];
    return (
      <>
        <ul>
          {rows.map((row) => (
            <li key={row.id}>
              <button {...menu.bind(row)}>{row.name}</button>
            </li>
          ))}
        </ul>
        <input aria-label="Nota" {...menu.bind(rows[0]!)} />
        <ContextMenu menu={menu} label="Azioni" items={items} />
      </>
    );
  }

  it('opens at the pointer on right click, with the rows of that object', () => {
    render(<Host />);
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Due' }), {
      clientX: 40,
      clientY: 60,
    });
    const menu = screen.getByRole('menu', { name: 'Azioni' });
    expect(menu.style.left).toBe('40px');
    expect(menu.style.top).toBe('60px');
    expect(within(menu).getByRole('menuitem', { name: /Apri Due/ })).toHaveFocus();
    expect(within(menu).getByRole('menuitem', { name: 'Esporta' })).toBeDisabled();
    expect(within(menu).getByText('Invio')).toBeInTheDocument();
    expect(within(menu).getByRole('separator')).toBeInTheDocument();
  });

  it('keeps the browser menu on Shift+right-click and on text fields', () => {
    render(<Host />);
    const shifted = fireEvent.contextMenu(screen.getByRole('button', { name: 'Uno' }), {
      shiftKey: true,
    });
    expect(shifted).toBe(true); // not default-prevented: the native menu opens
    expect(screen.queryByRole('menu')).toBeNull();
    expect(fireEvent.contextMenu(screen.getByRole('textbox', { name: 'Nota' }))).toBe(true);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('opens with Shift+F10 and with the menu key, at the element', async () => {
    const user = userEvent.setup();
    render(<Host />);
    const trigger = screen.getByRole('button', { name: 'Uno' });
    trigger.focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(screen.getByRole('menu', { name: 'Azioni' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
    await user.keyboard('{ContextMenu}');
    expect(screen.getByRole('menu', { name: 'Azioni' })).toBeInTheDocument();
  });

  it('moves with the arrows (skipping disabled rows), wraps, and runs the item with Enter', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<Host onOpen={onOpen} />);
    const trigger = screen.getByRole('button', { name: 'Uno' });
    trigger.focus();
    await user.keyboard('{ContextMenu}');
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menuitem', { name: 'Elimina' })).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('menuitem', { name: /Apri Uno/ })).toHaveFocus();
    await user.keyboard('{End}');
    expect(screen.getByRole('menuitem', { name: 'Elimina' })).toHaveFocus();
    await user.keyboard('{Home}{Enter}');
    expect(onOpen).toHaveBeenCalledWith({ id: '1', name: 'Uno' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('closes on an outside click, on scroll and on resize', async () => {
    const user = userEvent.setup();
    render(<Host />);
    const open = () => fireEvent.contextMenu(screen.getByRole('button', { name: 'Uno' }));
    open();
    await user.click(document.body);
    expect(screen.queryByRole('menu')).toBeNull();
    open();
    fireEvent.scroll(window);
    expect(screen.queryByRole('menu')).toBeNull();
    open();
    fireEvent(window, new Event('resize'));
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('a right click on another object moves the menu there', () => {
    render(<Host />);
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Uno' }));
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Due' }));
    expect(screen.getAllByRole('menu')).toHaveLength(1);
    expect(screen.getByRole('menuitem', { name: /Apri Due/ })).toBeInTheDocument();
  });

  it('shows nothing for an object without allowed actions', () => {
    function Empty() {
      const menu = useContextMenu<string>();
      return (
        <>
          <button {...menu.bind('x')}>Oggetto</button>
          <ContextMenu menu={menu} items={() => []} />
        </>
      );
    }
    render(<Empty />);
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Oggetto' }));
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('stays inside the viewport', () => {
    Object.defineProperty(window, 'innerWidth', { value: 300, configurable: true });
    Object.defineProperty(window, 'innerHeight', { value: 200, configurable: true });
    const spy = vi
      .spyOn(HTMLElement.prototype, 'getBoundingClientRect')
      .mockReturnValue({ width: 120, height: 100 } as DOMRect);
    render(<Host />);
    fireEvent.contextMenu(screen.getByRole('button', { name: 'Uno' }), {
      clientX: 290,
      clientY: 190,
    });
    const menu = screen.getByRole('menu');
    expect(menu.style.left).toBe('172px'); // 300 - 120 - 8
    expect(menu.style.top).toBe('92px'); // 200 - 100 - 8
    spy.mockRestore();
  });
});

describe('shortcuts', () => {
  function Probe({ keys, onRun }: { keys: string; onRun: () => void }) {
    useShortcut(keys, onRun, { description: `Prova ${keys}`, scope: 'Prova' });
    return null;
  }

  it('runs single keys, chords and mod combinations', async () => {
    const user = userEvent.setup();
    const single = vi.fn();
    const chord = vi.fn();
    const mod = vi.fn();
    render(
      <ShortcutsProvider>
        <Probe keys="n" onRun={single} />
        <Probe keys="g s" onRun={chord} />
        <Probe keys="mod+k" onRun={mod} />
      </ShortcutsProvider>,
    );
    await user.keyboard('n');
    expect(single).toHaveBeenCalledTimes(1);
    await user.keyboard('gs');
    expect(chord).toHaveBeenCalledTimes(1);
    await user.keyboard('gn');
    // A broken chord starts over: n still works.
    expect(chord).toHaveBeenCalledTimes(1);
    expect(single).toHaveBeenCalledTimes(2);
    await user.keyboard('{Control>}k{/Control}');
    expect(mod).toHaveBeenCalledTimes(1);
  });

  it('is ignored while typing in a field or driving a widget, except mod combinations', async () => {
    const user = userEvent.setup();
    const single = vi.fn();
    const mod = vi.fn();
    render(
      <ShortcutsProvider>
        <Probe keys="n" onRun={single} />
        <Probe keys="mod+k" onRun={mod} />
        <input aria-label="Campo" />
        <textarea aria-label="Testo" />
        <div contentEditable suppressContentEditableWarning role="textbox" aria-label="Editor" />
        <Select label="Scelta" options={[{ value: 'a', label: 'Alfa' }]} />
      </ShortcutsProvider>,
    );
    await user.type(screen.getByLabelText('Campo'), 'nn');
    await user.type(screen.getByLabelText('Testo'), 'n');
    await user.click(screen.getByRole('textbox', { name: 'Editor' }));
    await user.keyboard('n');
    screen.getByRole('combobox', { name: 'Scelta' }).focus();
    await user.keyboard('n');
    expect(single).not.toHaveBeenCalled();
    await user.click(screen.getByLabelText('Campo'));
    await user.keyboard('{Control>}k{/Control}');
    expect(mod).toHaveBeenCalledTimes(1);
  });

  it('is ignored while a dialog is open, unless registered inside it', async () => {
    const user = userEvent.setup();
    const outside = vi.fn();
    const inside = vi.fn();
    render(
      <ShortcutsProvider>
        <Probe keys="n" onRun={outside} />
        <Dialog open onClose={() => undefined} title="Finestra">
          <Probe keys="x" onRun={inside} />
        </Dialog>
      </ShortcutsProvider>,
    );
    await user.keyboard('n');
    expect(outside).not.toHaveBeenCalled();
    await user.keyboard('x');
    expect(inside).toHaveBeenCalledTimes(1);
  });

  it('does nothing without a provider and when disabled', async () => {
    const user = userEvent.setup();
    const run = vi.fn();
    function Disabled() {
      useShortcut('n', run, { enabled: false });
      return null;
    }
    render(
      <>
        <Probe keys="n" onRun={run} />
        <ShortcutsProvider>
          <Disabled />
        </ShortcutsProvider>
      </>,
    );
    await user.keyboard('n');
    expect(run).not.toHaveBeenCalled();
  });

  it('? opens a help dialog that lists what is registered, grouped by scope', async () => {
    const user = userEvent.setup();
    render(
      <ShortcutsProvider>
        <Probe keys="g s" onRun={() => undefined} />
        <Probe keys="mod+k" onRun={() => undefined} />
        <button>Altro</button>
      </ShortcutsProvider>,
    );
    screen.getByRole('button', { name: 'Altro' }).focus();
    await user.keyboard('?');
    const dialog = screen.getByRole('dialog', { name: 'Keyboard shortcuts' });
    const scope = within(dialog).getByRole('region', { name: 'Prova' });
    expect(within(scope).getByText('Prova g s')).toBeInTheDocument();
    expect(within(scope).getByText('Prova mod+k')).toBeInTheDocument();
    expect(within(dialog).getByRole('region', { name: 'General' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByRole('button', { name: 'Altro' })).toHaveFocus();
  });
});

describe('ContextMenu on an object without rows', () => {
  function Host({ allowed }: { allowed: boolean }) {
    const outer = useContextMenu<string>();
    const menu = useContextMenu<string>();
    return (
      <>
        <button {...menu.bind('x')}>Oggetto</button>
        <div {...outer.bind('y')}>
          <span {...menu.bind('x')}>Interno</span>
        </div>
        <ContextMenu
          menu={menu}
          items={() => (allowed ? [{ id: 'a', label: 'Azione', onSelect: () => undefined }] : [])}
        />
        <ContextMenu
          menu={outer}
          label="Esterno"
          items={() => [{ id: 'b', label: 'Altro', onSelect: () => undefined }]}
        />
      </>
    );
  }

  it('leaves the browser menu alone, for right click and keyboard', () => {
    render(<Host allowed={false} />);
    const target = screen.getByRole('button', { name: 'Oggetto' });
    expect(fireEvent.contextMenu(target)).toBe(true);
    expect(fireEvent.keyDown(target, { key: 'ContextMenu' })).toBe(true);
    expect(fireEvent.keyDown(target, { key: 'F10', shiftKey: true })).toBe(true);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('follows the rows of the latest render', () => {
    const { rerender } = render(<Host allowed={false} />);
    const target = screen.getByRole('button', { name: 'Oggetto' });
    rerender(<Host allowed />);
    expect(fireEvent.contextMenu(target)).toBe(false);
    expect(screen.getByRole('menuitem', { name: 'Azione' })).toBeInTheDocument();
  });

  it('lets the object around it open its own menu', () => {
    render(<Host allowed={false} />);
    fireEvent.contextMenu(screen.getByText('Interno'));
    expect(screen.getByRole('menu', { name: 'Esterno' })).toBeInTheDocument();
  });
});
