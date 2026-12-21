import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import {
  Avatar,
  Button,
  Card,
  CommandPaletteProvider,
  initials,
  Kbd,
  KeyValue,
  ModulePlate,
  PageLayout,
  ShortcutsProvider,
  useCommandItems,
  useCommandPalette,
  type CommandItem,
} from '.';

interface HostProps {
  items?: CommandItem[];
  search?: (query: string, signal: AbortSignal) => Promise<CommandItem[]>;
}

function Registrar({ items = [], search }: HostProps) {
  useCommandItems({ id: 'pages', group: 'Pagine', items });
  useCommandItems(
    search
      ? { id: 'docs', group: 'Documenti', search, debounceMs: 20, minLength: 2 }
      : { id: 'none', group: 'Vuoto', items: [] },
  );
  const open = useCommandPalette();
  return <button onClick={open}>Comandi</button>;
}

function Host(props: HostProps) {
  return (
    <MemoryRouter>
      <ShortcutsProvider>
        <CommandPaletteProvider>
          <Registrar {...props} />
        </CommandPaletteProvider>
      </ShortcutsProvider>
    </MemoryRouter>
  );
}

const base = (onSelect: () => void = () => undefined): CommandItem[] => [
  { id: 'a', label: 'Vai a Sessioni', onSelect, shortcut: 'g s' },
  { id: 'b', label: 'Vai a Risorse', onSelect: () => undefined, keywords: ['documenti'] },
];

describe('CommandPalette', () => {
  it('opens with Ctrl+K and from a button, lists grouped items and closes with Escape', async () => {
    const user = userEvent.setup();
    render(<Host items={base()} />);
    await user.keyboard('{Control>}k{/Control}');
    const dialog = screen.getByRole('dialog', { name: 'Comandi' });
    expect(within(dialog).getByRole('combobox', { name: /Cerca un comando/ })).toHaveFocus();
    expect(within(dialog).getByRole('group', { name: 'Pagine' })).toBeInTheDocument();
    expect(within(dialog).getAllByRole('option')).toHaveLength(2);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Comandi' }));
    expect(screen.getByRole('dialog', { name: 'Comandi' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: 'Comandi' })).toHaveFocus();
  });

  it('filters by label and keywords, moves with the arrows and runs with Enter', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<Host items={base(onSelect)} />);
    await user.keyboard('{Control>}k{/Control}');
    await user.keyboard('docum');
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual(['Vai a Risorse']);
    await user.clear(screen.getByRole('combobox'));
    expect(screen.getAllByRole('option')).toHaveLength(2);
    const input = screen.getByRole('combobox');
    expect(input).toHaveAttribute('aria-activedescendant', screen.getAllByRole('option')[0]!.id);
    await user.keyboard('{ArrowDown}');
    expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowDown}{Enter}');
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('runs an item with a click and says so when nothing matches', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    render(<Host items={base(onSelect)} />);
    await user.keyboard('{Control>}k{/Control}');
    await user.keyboard('zzz');
    expect(screen.getByRole('status')).toHaveTextContent('Nessun risultato.');
    await user.clear(screen.getByRole('combobox'));
    await user.click(screen.getByRole('option', { name: /Vai a Sessioni/ }));
    expect(onSelect).toHaveBeenCalledTimes(1);
  });

  it('searches providers on demand after a debounce, with a loading state', async () => {
    const user = userEvent.setup();
    let resolve: (items: CommandItem[]) => void = () => undefined;
    const search = vi.fn(
      () =>
        new Promise<CommandItem[]>((r) => {
          resolve = r;
        }),
    );
    render(<Host search={search} />);
    await user.keyboard('{Control>}k{/Control}');
    await user.keyboard('ransom');
    expect(await screen.findByText('Ricerca in corso…')).toBeInTheDocument();
    await waitFor(() => expect(search).toHaveBeenCalledTimes(1));
    expect(search).toHaveBeenCalledWith('ransom', expect.any(AbortSignal));
    await act(async () => {
      resolve([{ id: 'd1', label: 'Runbook ransomware', onSelect: () => undefined }]);
    });
    expect(await screen.findByRole('option', { name: 'Runbook ransomware' })).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Documenti' })).toBeInTheDocument();
  });
});

describe('layout and display primitives', () => {
  it('PageLayout sets the column width and renders the top bar as a toolbar', () => {
    render(
      <PageLayout width="narrow" topBar={<span>Barra</span>}>
        <p>Contenuto</p>
      </PageLayout>,
    );
    expect(screen.getByRole('toolbar', { name: 'Barra della pagina' })).toHaveTextContent('Barra');
    expect(screen.getByText('Contenuto').parentElement?.className).toMatch(/narrow/);
  });

  it('PageLayout without a bar has no toolbar and defaults to the standard width', () => {
    render(
      <PageLayout>
        <p>Contenuto</p>
      </PageLayout>,
    );
    expect(screen.queryByRole('toolbar')).toBeNull();
    expect(screen.getByText('Contenuto').parentElement?.className).toMatch(/default/);
  });

  it('Card has a heading, actions and a footer', () => {
    render(
      <Card title="Metadati" actions={<span>azione</span>} footer={<Button>Prova</Button>}>
        corpo
      </Card>,
    );
    expect(screen.getByRole('heading', { name: 'Metadati', level: 3 })).toBeInTheDocument();
    expect(screen.getByText('azione')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prova' })).toBeInTheDocument();
  });

  it('KeyValue is a description list', () => {
    render(
      <KeyValue
        items={[
          { label: 'Collezione', value: 'Incidenti' },
          { label: 'TLP', value: 'AMBER' },
        ]}
      />,
    );
    expect(screen.getAllByRole('term').map((n) => n.textContent)).toEqual(['Collezione', 'TLP']);
    expect(screen.getAllByRole('definition').map((n) => n.textContent)).toEqual([
      'Incidenti',
      'AMBER',
    ]);
  });

  it('Kbd renders a key cap', () => {
    const { container } = render(<Kbd>Ctrl</Kbd>);
    expect(container.querySelector('kbd')).toHaveTextContent('Ctrl');
  });

  it('Avatar shows initials and is named by the full name', () => {
    render(<Avatar name="Marco Rossi" />);
    expect(screen.getByRole('img', { name: 'Marco Rossi' })).toHaveTextContent('MR');
    expect(initials('marco.r')).toBe('MR');
    expect(initials('  ')).toBe('?');
    expect(initials('Laura')).toBe('L');
  });

  it('ModulePlate is a link with the module name and a written state', () => {
    render(
      <MemoryRouter>
        <ModulePlate label="Melchior" status="degraded" to="/stato" moduleId="melchior" />
        <ModulePlate label="Casper" status="down" to="/stato" compact />
      </MemoryRouter>,
    );
    const plate = screen.getByRole('link', { name: 'Melchior Degradato' });
    expect(plate).toHaveAttribute('href', '/stato');
    expect(plate).toHaveAttribute('data-module', 'melchior');
    // Compact: the words are still there for assistive technology.
    expect(screen.getByRole('link', { name: 'Casper Fermo' })).toBeInTheDocument();
  });
});
